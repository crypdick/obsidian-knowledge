# Roadmap

Design ideas and open decisions for future work.

## `grade:` YAML frontmatter property

Add a note-quality marker such as `grade: A` or `grade: stub` to support folder
scorecards, low-quality-note reminders, and an organizer grading mode.

Decide the scale, which notes require grades, and whether agents may suggest
grades or only humans may assign them.

## Single-note review mode

The knowledge curator already checks scope, provenance and staleness and can
make clear improvements in place. A separate proposal-only mode remains an idea.

Propose a diff for one note: tighten prose, triage links, suggest related notes,
check frontmatter, and suggest a grade. Possible triggers include a manual
`/improve-note <path>` command or a doctor recommendation.

Require confirmation before editing primary content and respect published-file
protection.

## Convention policy decisions

The shared scanner ignores code examples and HTML comments. Two proposals
remain open; neither changes current checks:

- Should an explicit `type: template` affect date reminders in dated folders?
  The write guard checks filenames before content may exist. Avoid promising
  an exemption that a new file cannot use.
- Should malformed frontmatter in an exact `_drafts/` path component get a
  separate advisory label? Keep parse failures visible and preserve write
  protections. Test both the doctor and the gardener before changing severity.
