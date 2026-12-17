# Operate

What to read while a build is running, after one fails, or when one is too slow.

| Page | What it answers |
|---|---|
| [Working Directory](../overview/working-directory.md) | What each stage writes under `-w/--working-dir`, where the logs and `summary.json` are, and what a rerun skips |
| [Troubleshooting](../reference/troubleshooting.md) | What an error message means and what to do about it, stage by stage |
| [Performance & Sizing](../install/performance.md) | How much hardware a build needs, how the host and Postgres are tuned, and how `carto` shares the CPUs |

Three more pages help:

- [`init.sh` Orchestrator](../walkthroughs/init-sh.md): the production build, its flags, and restarting it with `--from export`.
- [Publish](../pipeline/publish.md): the release layout in S3, and [what to do when a publish stops part-way](../pipeline/publish.md#if-a-publish-stops-part-way).
- [Known Issues](../project/known-issues.md): limits and open findings, in case what you hit is already known.
