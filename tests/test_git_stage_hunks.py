"""Tests for scripts/git_stage_hunks.py against throwaway git repositories."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'git_stage_hunks.py'
# Hermetic git: no user or system config (signing, hooks, colours), no inherited GIT_* state.
ENV = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

LOG = '# Log\n\n## [2026-09-28] update | Earlier entry\n\nEarlier body.\n\n'
FOREIGN = '## [2026-09-29] update | Other session\n\nForeign body.\n\n'
MINE = '## [2026-09-29] update | Stage tool MARK\n\nMy body.\n\n'
SECTION = r'^## \['
# The live wiki/LOG.md layout: the file ends with a content line and each entry is
# appended with its separator first, so git puts the blank line at the start of a block.
LOG_EOF = '# Log\n\n## [2026-09-28] update | Earlier entry\n\nEarlier body.\n'
FOREIGN_EOF = '\n## [2026-09-29] update | Other session\n\nForeign body.\n'
FOREIGN_EOF_2 = '\n## [2026-09-29] update | Third session\n\nThird body.\n'
MINE_EOF = '\n## [2026-09-29] update | Stage tool MARK\n\nMy body.\n'


class Repo:
    def __init__(self, root):
        self.root = Path(root)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, env=ENV, check=True,
                              capture_output=True, text=True).stdout

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def read(self, name):
        return (self.root / name).read_bytes().decode()

    def commit(self, files):
        for name, text in files.items():
            self.write(name, text)
        self.git('add', '--', *files)
        self.git('commit', '-q', '--no-verify', '-m', 'base')

    def index(self, name):
        return self.git('show', f':{name}')

    def state(self):
        return self.git('ls-files', '-s'), self.git('diff'), self.git('diff', '--cached')

    def stage(self, *args, cwd=None):
        return subprocess.run([sys.executable, '-B', str(SCRIPT), *args], cwd=cwd or self.root, env=ENV,
                              capture_output=True, text=True)


class StageHunksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(tmp.name)

    def log_with_two_appended_entries(self):
        self.repo.commit({'wiki/LOG.md': LOG})
        self.repo.write('wiki/LOG.md', LOG + FOREIGN + MINE)

    def test_only_the_matching_hunk_of_separate_hunks_is_staged(self):
        r = self.repo
        base = ''.join(f'line {i}\n' for i in range(1, 11))
        r.commit({'notes.md': base, 'other.md': 'other\n'})
        r.write('other.md', 'other, staged by someone else\n')
        r.git('add', 'other.md')
        work = 'mine MARK\n' + base + 'foreign tail\n'
        r.write('notes.md', work)
        out = r.stage('notes.md', '--match', 'MARK', '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('notes.md'), 'mine MARK\n' + base)
        self.assertEqual(r.read('notes.md'), work)
        self.assertIn('+foreign tail', r.git('diff', '--', 'notes.md'))
        self.assertEqual(r.index('other.md'), 'other, staged by someone else\n')
        self.assertIn('1 insertion', out.stdout)
        self.assertIn('plain git commit', out.stdout)

    def test_blank_separator_line_in_my_hunk_is_not_foreign(self):
        r = self.repo
        base = ''.join(f'line {i}\n' for i in range(1, 11))
        r.commit({'README.md': base})
        mine = base[:len('line 1\nline 2\n')] + 'My new paragraph MARK.\n\n' + base[len('line 1\nline 2\n'):]
        r.write('README.md', mine + 'foreign tail\n')
        out = r.stage('README.md', '--match', 'MARK', '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('README.md'), mine)
        self.assertIn('+foreign tail', r.git('diff', '--', 'README.md'))

    def test_section_start_stages_only_my_appended_log_entry(self):
        r = self.repo
        self.log_with_two_appended_entries()
        out = r.stage('wiki/LOG.md', '--match', 'Stage tool MARK', '--section-start', SECTION, '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('wiki/LOG.md'), LOG + MINE)
        self.assertEqual(r.read('wiki/LOG.md'), LOG + FOREIGN + MINE)
        unstaged = r.git('diff', '--', 'wiki/LOG.md')
        self.assertIn('+Foreign body.', unstaged)
        self.assertNotIn('+My body.', unstaged)

    def test_separator_first_append_stages_exactly_my_entry(self):
        for name, entries in (('mine first', [MINE_EOF, FOREIGN_EOF]),
                              ('mine between', [FOREIGN_EOF, MINE_EOF, FOREIGN_EOF_2]),
                              ('mine last', [FOREIGN_EOF, MINE_EOF])):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                r = Repo(tmp)
                r.commit({'LOG.md': LOG_EOF})
                work = LOG_EOF + ''.join(entries)
                r.write('LOG.md', work)
                out = r.stage('LOG.md', '--match', 'Stage tool MARK', '--section-start', SECTION, '--apply')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(r.index('LOG.md'), LOG_EOF + MINE_EOF)
                self.assertEqual(r.read('LOG.md'), work)
                self.assertEqual(r.git('diff', '--cached', '--check'), '')
                unstaged = r.git('diff', '--', 'LOG.md')
                self.assertIn('+Foreign body.', unstaged)
                self.assertNotIn('+My body.', unstaged)

    def test_section_mode_lists_lines_no_match_covers(self):
        # Another session's line in another format lands inside my section, which is taken whole.
        r = self.repo
        r.commit({'LOG.md': LOG_EOF})
        r.write('LOG.md', LOG_EOF + MINE_EOF + '- 2026-09-30 other session: foreign note\n')
        out = r.stage('LOG.md', '--match', 'Stage tool MARK', '--section-start', SECTION)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('2 line(s) taken whole without a --match', out.stdout)
        self.assertIn('unmatched +- 2026-09-30 other session: foreign note', out.stdout)
        self.assertIn('unmatched +My body.', out.stdout)

    def test_a_match_that_selects_several_units_is_noted(self):
        r = self.repo
        r.commit({'LOG.md': LOG_EOF})
        r.write('LOG.md', LOG_EOF + MINE_EOF.replace('My body.', 'Touched: [[shoes]]')
                + FOREIGN_EOF.replace('Foreign body.', 'Touched: [[shoes]]'))
        out = r.stage('LOG.md', '--match', '[[shoes]]', '--section-start', SECTION)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("note: --match '[[shoes]]' selects 2 change units", out.stdout)
        unique = r.stage('LOG.md', '--match', 'Stage tool MARK', '--section-start', SECTION)
        self.assertNotIn('note: --match', unique.stdout)

    def test_mixed_hunk_without_splitter_is_refused(self):
        r = self.repo
        self.log_with_two_appended_entries()
        before = r.state()
        out = r.stage('wiki/LOG.md', '--match', 'Stage tool MARK', '--apply')
        self.assertEqual(out.returncode, 2)
        self.assertIn('refused', out.stderr)
        self.assertIn('foreign +Foreign body.', out.stderr)
        self.assertEqual(r.state(), before)

    def test_no_match_exits_1_and_stages_nothing(self):
        r = self.repo
        self.log_with_two_appended_entries()
        before = r.state()
        out = r.stage('wiki/LOG.md', '--match', 'absent text', '--section-start', SECTION, '--apply')
        self.assertEqual(out.returncode, 1)
        self.assertIn('nothing matched', out.stderr)
        self.assertEqual(r.state(), before)

    def test_dry_run_changes_nothing(self):
        r = self.repo
        self.log_with_two_appended_entries()
        before = r.state()
        out = r.stage('wiki/LOG.md', '--match', 'Stage tool MARK', '--section-start', SECTION)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('dry run', out.stdout)
        self.assertIn('+My body.', out.stdout)
        self.assertNotIn('Foreign body.', out.stdout)
        self.assertEqual(r.state(), before)
        self.assertEqual(r.read('wiki/LOG.md'), LOG + FOREIGN + MINE)

    def test_rewritten_line_needs_a_match_for_the_old_text(self):
        r = self.repo
        r.commit({'a.md': 'alpha\nbeta\n'})
        r.write('a.md', 'alpha\nbeta MARK\n')
        out = r.stage('a.md', '--match', 'MARK', '--apply')
        self.assertEqual(out.returncode, 2)
        self.assertIn('foreign -beta', out.stderr)
        out = r.stage('a.md', '--match', 'MARK', '--match', 'beta', '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('a.md'), 'alpha\nbeta MARK\n')

    def test_multi_line_match_covers_a_whole_block(self):
        r = self.repo
        r.commit({'a.md': 'one\n'})
        r.write('a.md', 'one\nfirst MARK\nsecond line\n')
        self.assertEqual(r.stage('a.md', '--match', 'MARK').returncode, 2)
        out = r.stage('a.md', '--match', 'first MARK\nsecond line', '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('a.md'), 'one\nfirst MARK\nsecond line\n')

    def test_skipped_hunk_above_and_missing_final_newline(self):
        r = self.repo
        r.commit({'a.md': 'one\ntwo\n'})
        r.write('a.md', 'foreign head\none\ntwo\nmine MARK')
        out = r.stage('a.md', '--match', 'MARK', '--apply')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('a.md'), 'one\ntwo\nmine MARK')
        self.assertEqual(r.read('a.md'), 'foreign head\none\ntwo\nmine MARK')

    def test_subdirectory_path_with_space_and_unusual_diff_config(self):
        r = self.repo
        r.commit({'wiki/my log.md': 'one\ntwo\nthree\n'})
        for key, value in (('diff.noprefix', 'true'), ('diff.mnemonicPrefix', 'true'),
                           ('diff.relative', 'true'), ('color.ui', 'always'),
                           ('diff.interHunkContext', '5'), ('apply.whitespace', 'fix')):
            r.git('config', key, value)
        # A foreign hunk two lines below mine, and trailing spaces apply.whitespace=fix would strip.
        r.write('wiki/my log.md', 'one\nmine MARK  \ntwo\nthree\nforeign\n')
        out = r.stage('my log.md', '--match', 'MARK', '--apply', cwd=r.root / 'wiki')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(r.index('wiki/my log.md'), 'one\nmine MARK  \ntwo\nthree\n')

    def test_untracked_file_is_an_error(self):
        r = self.repo
        r.commit({'a.md': 'one\n'})
        r.write('new.md', 'x MARK\n')
        out = r.stage('new.md', '--match', 'MARK', '--apply')
        self.assertEqual(out.returncode, 2)
        self.assertIn('not a single tracked file', out.stderr)
        self.assertEqual(r.git('diff', '--cached'), '')


if __name__ == '__main__':
    unittest.main()
