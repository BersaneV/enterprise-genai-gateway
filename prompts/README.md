# Governed prompts

Each `prompts/<name>.yaml` lists versions of a prompt. A version is served only when its `status` is
`approved` **and** it carries an `approval` record; the highest semantic version wins unless one is
pinned.

## What "approved" means here, and what it does not

`approved` is a **release state** (the version may be served), not proof that a person reviewed it.
`.github/CODEOWNERS` lists `@BersaneV` for `/prompts/` and `/policies/`, but this is a solo
repository without branch protection: a pull request can be merged by its author with no review, and
earlier prompt versions were. The `approval` field therefore says so ("pending: CODEOWNERS review is
required at merge; ... no review has happened") instead of naming a reviewer or a date. When
branch protection requiring CODEOWNERS review is enabled, replace the text of a version with the
pull request that was actually reviewed.

New versions are added below existing ones, never edited in place.
