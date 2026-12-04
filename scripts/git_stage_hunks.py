#!/usr/bin/env python3
"""Stage only your own hunks of a file that other sessions have also changed.

Concurrent sessions share one working tree, so a file such as wiki/LOG.md can hold
changes from several of them. This reads the unstaged changes of FILE with zero
context (git diff -U0) and selects the hunks whose changed lines contain a --match
text (case-sensitive; one text may span several lines). With --section-start REGEX,
a pure-addition hunk holding several appended sections, such as wiki LOG entries,
is split at lines matching REGEX and only the sections that contain a match are
selected, each as a whole. A selected section is not refused for lines no --match
covers: the plan lists them as "unmatched", because another session's line that
does not start a section (for example a line in another format appended below your
entry) is absorbed into your section. Match text only your entry holds, such as its
heading, and read the unmatched lines before --apply. A --match that selects more
than one change unit is reported as a note.

A selected hunk with a changed line that no --match covers is refused and nothing is
staged: that line may belong to another session. For a line you rewrote, the removed
old text needs a --match too.

The default is a dry run that prints the plan and the patch. --apply stages it with
git apply --cached --unidiff-zero --recount and prints git diff --cached --stat for
FILE. The working tree and the index entries of other files are never touched.
Commit the result with plain git commit -m: a pathspec, -a, -o or -i commits the
whole working-tree file, foreign hunks included.

Exit codes: 0 selected (and staged with --apply), 1 nothing matched or no unstaged
changes, 2 refused or error.

Python 3.9+ standard library only.
"""
import argparse
import bisect
import itertools
import re
import subprocess
import sys
from dataclasses import dataclass, field

HUNK_RE = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
NO_EOL = '\\ No newline at end of file'
WHOLE_FILE = ('new file mode', 'deleted file mode', 'Binary files', 'GIT binary patch',
              'diff --cc', 'diff --combined')


class Refused(Exception):
    """FILE cannot be staged hunk by hunk, or a git command failed."""


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list = field(default_factory=list)  # [sign, text, ends_with_newline]


@dataclass
class Unit:
    """A hunk, or one piece of a pure-addition hunk split at section starts."""
    hunk: Hunk
    kind: str  # 'hunk', 'section' or 'preamble' (lines before the first section)
    lines: list
    covered: list

    @property
    def selected(self):
        return any(self.covered)

    @property
    def unmatched(self):
        """Non-blank lines of a selected section that no --match covers; taken whole, so shown."""
        if self.kind != 'section' or not self.selected:
            return []
        return [line for line, hit in zip(self.lines, self.covered) if not hit and line[1].strip()]

    @property
    def foreign(self):
        """Changed lines no --match covers; a selected section is taken whole.

        A blank or whitespace-only line belongs to nobody in particular (the
        separator around a new paragraph), so it never makes a hunk foreign."""
        if self.kind == 'section' or not self.selected:
            return []
        return [line for line, hit in zip(self.lines, self.covered) if not hit and line[1].strip()]


def git(args, cwd=None, stdin=None, check=True):
    """Run git without pathspec magic; stdout is decoded losslessly."""
    proc = subprocess.run(['git', '--literal-pathspecs', *args], cwd=cwd, capture_output=True,
                          input=None if stdin is None else stdin.encode('utf-8', 'surrogateescape'))
    proc.stdout = proc.stdout.decode('utf-8', 'surrogateescape')
    if check and proc.returncode:
        raise Refused(f"git {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc


def show(text):
    """Make text printable even when the file holds invalid UTF-8."""
    return text.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')


def parse_diff(text):
    """Split `git diff -U0` output for one file into its header lines and hunks."""
    header, hunks = [], []
    lines = text.split('\n')
    if lines[-1] == '':
        lines.pop()
    for line in lines:
        match = HUNK_RE.match(line)
        if match:
            hunks.append(Hunk(*(1 if value is None else int(value) for value in match.groups())))
        elif not hunks:
            if line.startswith(WHOLE_FILE):
                raise Refused(f'not a line-level text change ({line.strip()}); stage it with git add')
            header.append(line)
        elif line.startswith(('-', '+')):
            hunks[-1].lines.append([line[0], line[1:], True])
        elif line.startswith('\\') and hunks[-1].lines:
            hunks[-1].lines[-1][2] = False
        else:
            raise Refused(f'unexpected line in git diff output: {show(line)!r}')
    return header, hunks


def coverage(lines, matches):
    """Mark changed lines that a --match covers. Each run of removed or added lines is
    searched as one text, so a match may span lines; a line owns its newline."""
    covered = []
    for _, run in itertools.groupby(lines, key=lambda line: line[0]):
        run = list(run)
        text = '\n'.join(line[1] for line in run)
        starts = list(itertools.accumulate((len(line[1]) + 1 for line in run[:-1]), initial=0))
        hits = [False] * len(run)
        for match in matches:
            at = text.find(match)
            while at >= 0:
                first = bisect.bisect_right(starts, at) - 1
                last = bisect.bisect_right(starts, at + len(match) - 1) - 1
                hits[first:last + 1] = [True] * (last - first + 1)
                at = text.find(match, at + 1)
        covered += hits
    return covered


def section_cuts(lines, starts):
    """Where each appended section begins. Blank separator lines go with the section
    they introduce when the hunk ends with a content line (entries appended as
    '\\n## ...', the wiki LOG layout), and with the section above when the hunk ends
    with a blank line (entries that carry their own trailing separator)."""
    if not lines[-1][1].strip():
        return starts
    cuts, floor = [], 0
    for start in starts:
        cut = start
        while cut > floor and not lines[cut - 1][1].strip():
            cut -= 1
        cuts.append(cut)
        floor = start + 1
    return cuts


def split_units(hunks, matches, section_start=None):
    """Turn hunks into selection units, splitting appended sections when asked."""
    units = []
    for hunk in hunks:
        covered = coverage(hunk.lines, matches)
        starts = []
        if section_start and all(line[0] == '+' for line in hunk.lines):
            starts = [i for i, line in enumerate(hunk.lines) if section_start.search(line[1])]
        if not starts:
            units.append(Unit(hunk, 'hunk', hunk.lines, covered))
            continue
        cuts = [0, *section_cuts(hunk.lines, starts), len(hunk.lines)]
        pieces = [Unit(hunk, 'section' if i else 'preamble', hunk.lines[a:b], covered[a:b])
                  for i, (a, b) in enumerate(zip(cuts, cuts[1:])) if b > a]
        # A hunk that both starts and ends with blank lines leaves a blank preamble; it
        # carries no ownership, so keep it with the first selected section.
        if pieces[0].kind == 'preamble' and not any(line[1].strip() for line in pieces[0].lines):
            blank = pieces.pop(0)
            target = next((unit for unit in pieces if unit.selected), pieces[0])
            target.lines, target.covered = blank.lines + target.lines, blank.covered + target.covered
        units += pieces
    return units


def describe(unit):
    hunk = unit.hunk
    added = sum(line[0] == '+' for line in unit.lines)
    label = next((line[1].strip() for line in unit.lines if line[1].strip()), '(blank lines)')
    label = label if len(label) <= 72 else label[:69] + '...'
    return (f'@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@ '
            f'{unit.kind} +{added} -{len(unit.lines) - added}  {show(label)}')


def build_patch(header, units):
    """Render the selected units as a zero-context patch against the index. Selected
    pieces of one split hunk share its insertion point, so they become one hunk."""
    out = [line for line in header if line.startswith(('diff --git ', '--- ', '+++ '))]
    groups = []
    for unit in units:
        if groups and groups[-1][0] is unit.hunk:
            groups[-1][1].extend(unit.lines)
        else:
            groups.append((unit.hunk, list(unit.lines)))
    offset = 0
    for hunk, lines in groups:
        added = sum(line[0] == '+' for line in lines)
        position = (hunk.old_start - 1 if hunk.old_count else hunk.old_start) + offset
        out.append(f'@@ -{hunk.old_start},{hunk.old_count} +{position + 1 if added else position},{added} @@')
        for sign, text, eol in lines:
            out.append(sign + text)
            if not eol:
                out.append(NO_EOL)
        offset += added - hunk.old_count
    return '\n'.join(out) + '\n'


def run(args, cwd=None):
    top = git(['rev-parse', '--show-toplevel'], cwd).stdout.strip()
    names = [name for name in git(['ls-files', '--full-name', '-z', '--', args.file], cwd).stdout.split('\0') if name]
    if len(names) != 1:
        raise Refused(f'{args.file} is not a single tracked file'
                      + ('' if names else ' (a new file has no foreign hunks: stage it with git add)'))
    name = names[0]
    header, hunks = parse_diff(git(['diff', '-U0', '--inter-hunk-context=0', '--no-color', '--no-ext-diff',
                                    '--no-textconv', '--no-relative', '--src-prefix=a/', '--dst-prefix=b/',
                                    '--', name], top).stdout)
    if not hunks:
        print(f'{show(name)}: no unstaged content changes', file=sys.stderr)
        return 1
    units = split_units(hunks, args.match, args.section_start)
    selected = [unit for unit in units if unit.selected]
    print(f'{show(name)}: {len(selected)} of {len(units)} change units selected')
    for unit in units:
        print(('  select  ' if unit.selected else '  skip    ') + describe(unit))
        if unit.unmatched:
            print(f'          {len(unit.unmatched)} line(s) taken whole without a --match; check they are yours:')
            print('\n'.join(f'    unmatched {sign}{show(text)}' for sign, text, _ in unit.unmatched))
    for match in args.match:
        hits = sum(any(coverage(unit.lines, [match])) for unit in selected)
        if hits > 1:
            print(f'note: --match {show(match)!r} selects {hits} change units; if they are not all yours, '
                  'use text only your change holds (for a LOG entry, its heading)')
    mixed = [unit for unit in units if unit.foreign]
    if mixed:
        print('refused, nothing staged: selected changes also hold lines that no --match covers '
              'and that may belong to another session:', file=sys.stderr)
        for unit in mixed:
            print(f'  {describe(unit)}', file=sys.stderr)
            print('\n'.join(f'    foreign {sign}{show(text)}' for sign, text, _ in unit.foreign), file=sys.stderr)
        print('Split appended sections with --section-start, or add a --match for each line that is yours '
              '(including the old text of a line you rewrote).', file=sys.stderr)
        return 2
    if not selected:
        print(f'nothing matched in {show(name)}; nothing staged', file=sys.stderr)
        return 1
    if any(line.startswith('old mode') for line in header):
        print('note: the file mode change is not staged')
    patch = build_patch(header, selected)
    if not args.apply:
        print('dry run, nothing staged; --apply would stage this patch:')
        print(show(patch), end='')
        return 0
    staged_before = git(['diff', '--cached', '--quiet', '--', name], top, check=False).returncode
    # --whitespace=nowarn: stage the working-tree bytes even under apply.whitespace=fix/error.
    git(['apply', '--cached', '--unidiff-zero', '--recount', '--whitespace=nowarn', '-'], top, stdin=patch)
    if staged_before:
        print(f'note: {show(name)} already had staged changes; review git diff --cached before committing')
    print(show(git(['diff', '--cached', '--stat', '--no-color', '--', name], top).stdout), end='')
    if git(['diff', '--quiet', '--', name], top, check=False).returncode:
        print(f'note: {show(name)} keeps unstaged changes; commit with plain git commit -m, since a pathspec, '
              '-a, -o or -i would commit the whole working-tree file')
    return 0


def nonempty(text):
    if not text:
        raise argparse.ArgumentTypeError('--match text must not be empty')
    return text


def regex(text):
    try:
        return re.compile(text)
    except re.error as exc:
        raise argparse.ArgumentTypeError(f'invalid regex {text!r}: {exc}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('file', metavar='FILE')
    parser.add_argument('--match', action='append', required=True, type=nonempty, metavar='TEXT',
                        help='text that marks your changes; repeatable')
    parser.add_argument('--section-start', type=regex, metavar='REGEX',
                        help=r"split pure-addition hunks at lines matching REGEX, e.g. '^## \['")
    parser.add_argument('--apply', action='store_true', help='stage the selection (default: dry run)')
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Refused as exc:
        print(f'error: {show(str(exc))}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
