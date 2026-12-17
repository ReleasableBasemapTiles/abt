# Project

How the project is run: contributing, tests and CI, the mirror repositories, and the record of its code reviews.

| Page | What it covers |
|---|---|
| [Contributing](contributing.md) | The commit and pull-request rules, running the tests before a change, and the CI that checks it |
| [Testing](testing.md) | Every test suite, how to run it, and what CI enforces |
| [Upstream Mirrors](mirrors.md) | How `abtv2-tools/` and `rbt-schema/` are published as standalone repositories, and what to do when one diverges |
| [Security](security.md) | How to report a security issue |
| [Known Issues](known-issues.md) | Every open finding from the code reviews, with its status. Kept current |
| [Rust Assessment](rust-assessment.md) | Whether to rewrite the Python in Rust, and where Rust would help |

## Code reviews

Each review page records what was found on its date, so parts of the older ones no longer describe the code. [Known Issues](known-issues.md) has what is still open.

| Review | Scope |
|---|---|
| [December 2026](code-review-2026-12.md) | Performance of the Python, SQL and shell; documentation accuracy and navigation |
| [November 2026](code-review-2026-11.md) | The whole monorepo: onboarding, reliability and build speed |
| [September 2026](code-review-2026-09.md) | The whole monorepo: bugs, onboarding and build speed |
| [First review](code-review-findings.md) | `abtv2-tools` and `vundler-rs`: findings R1 to R10 |
