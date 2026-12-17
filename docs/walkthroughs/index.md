# Walkthroughs

Three ways to run the pipeline end to end. Each needs a host set up as [Install](../install/index.md) describes.

| Walkthrough | Use it to | Scale |
|---|---|---|
| [Norway](norway.md) | Learn the stages, check a new host, or try a schema or SQL change | One Geofabrik extract, a PBF of about 1.4 GB, in one projection |
| [`init.sh` Orchestrator](init-sh.md) | Build a release: every stage, three projections, PMTiles and the publish step, in one command | The planet. It runs for hours to days |
| [Planet](planet.md) | Run the planet build one stage at a time, to see or control each step | The planet, in one projection |

Start with Norway. When a step fails, [Troubleshooting](../reference/troubleshooting.md) has a section for each stage, and [Working Directory](../overview/working-directory.md#logs) says where its logs are.
