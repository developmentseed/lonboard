# Agent instructions

These are the rules of this repository for a coding agent. `DEVELOP.md` has the setup and the commands.

## Tests

- **Conserve the browser tests.** The tests in `tests/ui/` drive a real page in Chromium. Each one takes about 3 seconds, and together they are nearly all of the time of a test run. So add one only with intent.
- **Before you add a browser test, say what it tests that only a page can show:** what the map draws, or what the page and Python send to each other. Write that in the docstring of the test, or in a comment on its case.
- **Test the rest outside `tests/ui/`:** a value that Python computes, an error, the state of a trait, or what a trait serializes.
- **One browser test for one behavior of the page.** Do not add a browser test for a case that differs only in Python. Where two checks need the same page, make them one test.
- Kyle's words, on 2026-12-14: "we should conserve ui tests; we should be intentional about what those tests are actually testing".
