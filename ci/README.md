# Nengo Core compatibility checks

Run from the repository root in Windows Command Prompt with Git and Python 3.13
on PATH. The launcher needs Python 3.11 or later. On macOS and Linux replace
`py -3.13` with `python3.13`. Preview requires only the launcher. Execution
also needs pip, venv, package access and each target interpreter installed.

## How a run works

Start with `ci/run.py` (formerly `ci/local.py`). The launcher handles both
developer commands and hosted jobs. Replace the script name in old reports
when replaying them on this revision.

1. `main()` reads the arguments. It asks `matrix.py` to resolve the requested
   jobs from `matrix.toml` and filters them to the host OS. A dry run stops here.
2. `execute()` snapshots tracked files and prepares a wheel if requested.
   Local runs can build once for several jobs. The pilot builds in a separate
   job and passes the wheel and its checksum to the runner.
3. `validate()` creates a fresh environment for each target and installation
   method. It runs `check_install.py` and `test_runtime.py` inside that
   environment. Runtime stops here. Basic and Full install their extra
   requirements, check the resulting environment and run pytest.
4. `reporting.py` records each stage as it happens. The runner removes the
   temporary environments and keeps the reports for diagnosis.

The launcher runs `test_matrix.py`, `test_reporting.py` and `test_aggregate.py` separately via
unittest in the infrastructure job. These checks need no Nengo installation.

## Developer actions

1. For an ordinary code change, run the focused checks below. Reproduce a
   failure with the same Python, NumPy, profile and installation mode. Remove
   the pytest filter to exercise the default suite.
2. For a compatibility change, edit **ci/matrix.toml**. Add candidates with
   evidence for the intended OS and architecture. Review Quick and PR membership,
   boundary checks, and any platform constraint with its removal condition.
   Review the generated diff before describing a target as supported.
3. Regenerate and check the tables from the repository root. Only the marked
   region below is generated. The check exits nonzero on drift and never writes.
   Include both the TOML and README in the same change. No bot commits are needed.

       py -3.13 ci\matrix.py --update-docs
       py -3.13 ci\matrix.py --check-docs
       py -3.13 ci\matrix.py --selection pr
       py -3.13 -m unittest discover -s ci -p "test_matrix.py"
       git diff -- ci/matrix.toml ci/README.md

4. For a change to package requirements, edit **.nengobones.yml**. Keep
   `ci_basic` flat. The template renders it as `[dependency-groups].basic`
   in `pyproject.toml`. Edit the YAML list once and regenerate the TOML.
   The launcher reads the generated list without installing NengoBones.
   YAML anchors share requirements with the published extras. Use the existing
   NengoBones tooling environment to regenerate affected files and run
   `bones check --verbose`. Review .templates/pyproject.toml.template when
   changing the rendering. Commit inputs and generated outputs together.
   Keep NengoBones outside the test environments.
5. Before opening a PR, stage new files explicitly, review `git diff --cached`
   and run `git diff --cached --check`. Exclude virtual environments, local
   nengorc files, logs and build leftovers. Report the modes, actual versions,
   warnings, skips and failures. Documentation drift belongs in a separate
   static check when hosted CI is connected.

## Compatibility targets

The table shows effective CI targets, not package installation requirements.
Each Python row sets a NumPy floor candidate and a reference version. Tool
versions inherit from `[reference_tools]` unless a Python row overrides them.
Only the Linux boundary table lists additional fixed probes. A dash means
there is no tool pin for that row.
Counts use reference pins, three platforms and paired source and wheel runs.
The proposed TensorFlow check stays outside these counts until verified.
The source run owns the setup script and example notebook tests. Both
installations run the shared package tests.

<!-- matrix:start -->

| Python | Target | NumPy floor | NumPy ref | pytest | Matplotlib | SciPy | scikit-learn |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 3.5 | Blocked runtime | — | 1.18.5 | — | — | — | — |
| 3.6 | Blocked runtime | — | 1.19.5 | — | — | — | — |
| 3.7 | Blocked runtime | — | 1.21.6 | — | — | — | — |
| 3.8 | Full | 1.19.0 | 1.24.4 | 8.3.5 | 3.7.5 | 1.10.1 | 1.3.2 |
| 3.9 | Full | 1.19.3 | 1.26.4 | 8.4.2 | 3.9.4 | 1.13.1 | 1.6.1 |
| 3.10 | Full | 1.21.3 | 2.2.6 | 8.4.2 | 3.10.7 | 1.15.3 | 1.7.2 |
| 3.11 | Full | 1.23.4 | 2.2.6 | 8.4.2 | 3.10.7 | 1.15.3 | 1.7.2 |
| 3.12 | Full | 1.26.0 | 2.2.6 | 8.4.2 | 3.11.2 | 1.15.3 | 1.10.0 |
| 3.13 | Full | 2.1.0 | 2.2.6 | 8.4.2 | 3.11.2 | 1.15.3 | 1.10.0 |
| 3.14 | Full | 2.3.2 | 2.3.5 | 8.4.2 | 3.11.2 | 1.16.3 | 1.7.2 |
| 3.15 | Full | 2.5.2 | 2.5.5 | 8.4.2 | 3.11.2 | 1.18.1 | 1.10.0 |

| Selection | Base Python versions | Jobs | Installations |
| --- | --- | --- | --- |
| pilot | 3.13 | 3 | 6 |
| quick | 3.8, 3.13, 3.15 | 10 | 20 |
| pr | 3.8, 3.10, 3.11, 3.13, 3.14, 3.15 | 24 | 48 |
| all | 3.8, 3.9, 3.10, 3.11, 3.12, 3.13, 3.14, 3.15 | 30 | 60 |

| Linux check | Python | Profile | NumPy |
| --- | --- | --- | --- |
| Optional dependency fallback | 3.13 | basic | 2.2.6 |
| NumPy floor | 3.8 | runtime | 1.19.0 |
| NumPy 2 transition | 3.9 | basic | 2.0.2 |
| Upper boundary | 3.11 | basic | 2.4.6 |
| Reference interpreter floor | 3.13 | basic | 2.1.0 |
| Synapse regression | 3.13 | basic | 2.5.5 |

<!-- matrix:end -->

## Preview without installing

    py -3.13 ci\matrix.py --selection quick
    py -3.13 ci\matrix.py --selection pr --os windows
    py -3.13 ci\matrix.py --selection all --versions latest --format json
    py -3.13 ci\matrix.py --selection experimental
    py -3.13 ci\run.py --selection quick --dry-run

Quick is for manual development. PR samples lifecycle boundaries. All covers
every regular target for release checks (reference) or monthly discovery
(latest). JSON contains an include array for the hosted workflow.
Preview includes other operating systems. Local execution uses only this OS.
Experimental interpreters are blocked by package metadata and appear only in
human previews. Evaluate them with NumPy alone after resolving metadata,
interpreter availability and the pre-3.8 installation checker limitation.

## Choosing dependency versions

`--selection` chooses the jobs. `--versions` controls dependency resolution
for base jobs. The normal pilot uses reference versions.

| Strategy | NumPy at runtime | Test tools for Basic and Full |
| --- | --- | --- |
| reference | Fixed reference version | Selected direct dependencies pinned |
| minimum | Fixed NumPy floor candidate | Resolved by pip |
| latest | Resolved by pip | Resolved by pip |

### Which boundaries to test

- Runtime dependencies get a floor check. Today only NumPy is mandatory.
  Validate the declared floor with the oldest supported Python in a Runtime
  job. Per-interpreter floors are candidates for targeted investigation.
  A Full job with minimum NumPy can fail because optional tools require
  newer NumPy, even when the Runtime job succeeds.
- Use Basic and Full to exercise absence and presence of optional packages.
  Add fixed probes for compatibility transitions or reproducible regressions.
  Record the reason in the boundary row. These pins never set package limits.
- Use reference jobs for change review. The shared pins cover selected
  direct dependencies. Transitive packages and unpinned plugins may change.
  Compare the generated table before committing a shared default change.
- Use latest for dependency discovery. In a fresh environment pip first
  resolves the runtime, then adds the requested tools keeping NumPy fixed.
  No reference tool pins apply to base jobs. Platform rules still apply.
  Inspect the actual inventories before attributing a failure to one package.
- Keep documentation and build tools in their own checks. Review declared
  lower bounds for extras separately. CI does not certify every combination
  of historic tool versions.

PR and All retain fixed boundary rows under every strategy. Use Pilot for
one Full target per platform without extra boundary rows. To investigate an unexpected
failure, rerun the same revision and filter with reference versions first.
Do not apply the temporary pytest constraint to the discovery run.

Compare plans without installing packages.

    py -3.13 ci\matrix.py --selection quick --versions minimum
    py -3.13 ci\matrix.py --selection quick --versions reference
    py -3.13 ci\matrix.py --selection quick --versions latest

## Fork pilot

The fork uses one workflow with independent runs. Each push selects a
subset of the shared matrix before GitHub creates the jobs. The summary
expects only that subset. A queued macOS job cannot hold up the Linux and
Windows summary. Normal pushes to `ci/pilot` do not trigger this workflow.

| Push branch | Selection | Platforms and runners | Dependencies |
| --- | --- | --- | --- |
| `ci/pilot-run` | pilot | ubuntu-24.04, windows-latest | reference |
| `ci/pilot-suite` | pilot | ubuntu-24.04, windows-latest | reference |
| `ci/pilot-quick` | quick | ubuntu-24.04, windows-latest | reference |
| `ci/pilot-quick-suite` | quick | ubuntu-24.04, windows-latest | reference |
| `ci/pilot-all-suite` | all | ubuntu-24.04, windows-latest | reference |
| `ci/pilot-latest` | pilot | ubuntu-24.04 | latest |
| `ci/pilot-macos` | pilot | macos-latest (ARM64) | reference |
| `ci/pilot-macos-intel` | pilot | macos-15-intel (x64) | reference |

Linux validation uses Ubuntu 24.04 across the matrix so the OS stays
constant when comparing Python versions. The [setup-python manifest](https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json)
has no x64 builds of Python 3.8 or 3.9 for Ubuntu 26.04. Check every target
and the launcher before upgrading the validation image. Planning, CI script
checks, packaging and aggregation continue to use ubuntu-latest.

Preview the hosted selections from the repository root. Repeat `--os` to
include several platforms. Omitting it shows the complete selection from
the generated table above. Local execution still filters to the host OS.

    py -3.13 ci\matrix.py --selection pilot --os linux --os windows
    py -3.13 ci\matrix.py --selection quick --os linux --os windows
    py -3.13 ci\matrix.py --selection pilot --versions latest --os linux
    py -3.13 ci\matrix.py --selection pilot --os macos

Each target runs source and wheel separately. Full and Basic select
dependencies. The three suite branches run the default suite
without a keyword filter. Other branches select `test_node and test_len`.
The suite retains Nengo's default skips and exclusions. Compare source
and wheel collection counts as well as failures before assuming parity.

Preview the suite targets, reproduce both installs on the local host, or
trigger the hosted suite independently with the last command.

    py -3.13 ci\matrix.py --selection pilot --os linux --os windows
    py -3.13 ci\run.py --selection pilot -- -q --tb=short
    git push origin HEAD:refs/heads/ci/pilot-suite

To run the same suite across Quick targets, including the Linux Basic row:

    py -3.13 ci\matrix.py --selection quick --os linux --os windows
    git push origin HEAD:refs/heads/ci/pilot-quick-suite

To include all Linux and Windows reference targets and boundary cases,
including Quick, use the following commands. Runtime targets stop after
the NumPy-only checks and simulation.

    py -3.13 ci\matrix.py --selection all --os linux --os windows
    git push origin HEAD:refs/heads/ci/pilot-all-suite

The launcher stays on Python 3.13. Each run builds its own pure Python wheel once on Ubuntu.
Revisit this if native extensions are introduced.

Check the fork destination, then push the reviewed commit to the desired
branches. These examples start three independent runs of the same revision.

    git remote get-url --push origin
    git push origin HEAD:refs/heads/ci/pilot-quick
    git push origin HEAD:refs/heads/ci/pilot-macos
    git push origin HEAD:refs/heads/ci/pilot-macos-intel

Both macOS runs share target IDs. Use the branch and the report's `arch`
field to distinguish them. Compare queue time separately from execution
time. The images can also differ in OS version. To repeat an unchanged
commit, use **Re-run all jobs** so all reports belong to the same attempt.

Infrastructure checks, matrix selection and the distribution build run
independently. Source needs only the matrix. Wheel also needs the built
distribution and verifies its SHA-256. Download the source and wheel reports
from the run page within seven days. If setup failed before a report was
created, inspect the failed step log. No publishing or deployment is involved.
The fork guard and trigger are temporary. Review both before upstream use.

### How the pilot passes data between jobs

The push starts three independent jobs. The CI script checks contribute
to the overall result but do not gate the Nengo tests. Source can still
run if packaging fails. Both test jobs try to upload reports after failures.

```mermaid
flowchart TD
    push[Pilot branch push] --> select
    push --> infrastructure[Infrastructure checks]
    push --> sdist
    subgraph plan[Select compatibility targets]
        config[matrix.toml] --> select[matrix.py with branch selection]
        select --> rows[Export JSON include array]
    end
    subgraph build[Build distributions]
        sdist[Build sdist] --> wheel[Build wheel from sdist]
        wheel --> hash[Export wheel SHA-256]
        wheel --> upload[Upload both distributions]
    end
    rows -->|Expand each row| source[Source job per target]
    rows -->|Expand each row| installed[Wheel job per target]
    hash -->|Job output| installed
    upload -->|Download artifact| installed
    source --> editable[Run editable install checks]
    installed --> verify[Verify wheel checksum]
    verify --> test[Run wheel install checks]
    editable --> sr[Source report]
    test --> wr[Wheel report]
    rows -->|Expected targets| summary[Summarize results]
    infrastructure -->|Status| summary
    hash -->|Expected digest| summary
    sr --> summary
    wr --> summary
    summary --> page[GitHub run summary]
    summary --> files[Combined Markdown and JSON]
```

Read the workflow by dependency, even when a declaration appears above its
producer. A step writes a named value to `$GITHUB_OUTPUT`. At job completion,
the job exposes selected step outputs to jobs that list it in `needs`.

| Value | Producer | Consumer |
| --- | --- | --- |
| Target list | `steps.plan.outputs.matrix` | Both strategies decode `needs.plan.outputs.matrix` with `fromJSON` |
| Target ID | The current row's `job` field from `matrix.py` | `matrix.job` labels the job and becomes `JOB_ID` for `ci/run.py --job` |
| Target interpreter | `matrix.python` selects the version for the setup step | `steps.target.outputs.python-path` becomes `TARGET` for `--target-python` |
| Wheel digest | `steps.hash.outputs.sha256` | Wheel passes `needs.build.outputs.sha256` to `--sha256` |
| Distribution files | Build uploads the `distributions` artifact | Wheel downloads the files into `dist/` |

The YAML alias `*test_strategy` repeats the matrix definition.
`*setup_target_python` repeats only the interpreter setup step.
Each job runs its own copy. In report names, `github.job` identifies
the installation method (`source` or `wheel`) and `matrix.job` identifies
the compatibility target.

The shared `&launcher` step selects Python for the CI scripts before
the planner reads the matrix. Change this version in the workflow.
Change Nengo test versions in `ci/matrix.toml`. When updating an action,
verify the release commit in that action's repository and update both
the pinned SHA and its adjacent release comment.

## Run one matrix target locally or on a hosted runner

Use the same launcher in both environments. Copy the job ID from the preview
or the JSON include entry. Run it on the matching OS.

    py -3.13 ci\matrix.py --selection quick --os windows
    py -3.13 ci\run.py --job windows-py3.13-full-np2.2.6-reference --dry-run
    py -3.13 ci\run.py --job windows-py3.13-full-np2.2.6-reference -- -q -k "test_node and test_len"

Job IDs are independent of ordering. The default lookup searches all regular
targets. Add --selection quick or --selection pr to require membership.
Use the same --versions strategy as the preview. A pinned suffix distinguishes
boundary tests that keep reference tool pins. Each job runs both installation
methods unless --install source or --install wheel is specified.

Pass --target-python with an executable path to override automatic discovery.
This checks the interpreter version even during preview and requires a single
target Python version. The launcher still handles the build. The runner checks
each created environment before installing Nengo.

In summary.json each job records its target, installation mode and reproduction
command. After environment creation it also records the actual interpreter path,
version, OS and architecture. Replay on the same revision and OS. The command
uses automatic interpreter discovery. Supply --target-python when needed and
adjust any external wheel or constraints paths. Compare dependency inventories
when reproducing failures involving unpinned packages.

## Run locally

    py -3.13 ci\run.py --python 3.13
    py -3.13 ci\run.py --python 3.8 --numpy 1.19.5
    py -3.13 ci\run.py --profile basic -- -q -k "test_node and test_len"
    py -3.13 ci\run.py --profile full -- -q -k "test_node and test_len"
    py -3.13 ci\run.py --selection quick -- -q -k "test_node and test_len"

A single invocation defaults to the launcher version, runtime and both modes.
Use --install source or --install wheel to isolate a mode. A selection owns
Python, profile and NumPy. Use --python, --profile and --numpy only for
individual jobs. Arguments after -- go to pytest where applicable. Relative
test outputs are temporary. Use a different absolute report path for each run.

- Runtime always runs first in each environment. It checks Python, import
  origin, NumPy, dependency isolation and the 100-step simulation.
- Basic adds pytest, its fixture plugins and Matplotlib. Jupyter, IPython,
  SciPy and scikit-learn must be absent. Full installs tests and optional
  extras without requesting docs. Neither profile enables slow or SPA by default.
- For the known pytest plugin issue, add --constraints ci/pilot-constraints.txt
  before -- if needed. Incompatible requirements fail installation.
- Local validation snapshots current contents of Git-tracked files, including
  unstaged edits and staged additions. Stage new source files before testing.
  The launcher and matrix run directly from ci/. New scripts can be tried
  before staging. The build uses the launcher once per invocation. The runner
  checks the wheel hash before each installation. To test an existing artifact
  pass --wheel PATH --sha256 EXPECTED_DIGEST from the corresponding build.
- A failed wheel build leaves source validation available. Jobs use fresh
  virtual environments and continue after command failures. Any failed mode
  gives a nonzero final exit status. Temporary distributions and environments
  are removed on exit. The pilot does not publish packages.

## Reading the combined report

Start on the GitHub run Summary page. The final job lists upstream results,
installation outcomes, failed stages, JUnit failures and selected timings.
Expand the reproduction section for commands. Use the original job logs for
setup failures and the individual report artifacts for detailed evidence.
The `combined-report-<attempt>` artifact contains `combined.md` and
`combined.json` for seven days. The JSON includes per-installation timings,
pytest counts, recorded test IDs, pinned packages and replay commands.

Failed runs show the affected targets, failed stage, available exception
or test names and replay commands. Timing data remains in combined.json.
The summary job succeeds when it correctly reports upstream failures.
Validation jobs still fail the workflow. Missing or invalid evidence can
fail the summary job itself. Local aggregation retains a nonzero exit
for failed validation.

The summary runs after failures unless cancelled. Missing, blocked, duplicate
or unreadable reports and unsuccessful upstream jobs prevent a passing result.
It checks both installation modes against the plan and compares reported wheel
hashes to the build output. Use **Re-run all jobs** for a complete new summary.
A partial retry leaves missing reports because earlier attempts are excluded.

Different Python versions, package inventories, deselected counts and JUnit
IDs are observations for review. Compare like profiles and filters. JUnit IDs
describe reported tests, not all collected tests. Deselected counts are read
from pytest output when present. Matching inventories do not establish that
seeds or effective configuration match.

To combine a local run from the repository root, replace RUN with the UTC
folder name printed by the runner.

    py -3.13 ci\aggregate.py --reports .ci-reports\RUN --output .ci-reports\RUN\combined

For downloaded reports, extract both report ZIPs into separate subfolders
under one empty directory and point --reports at that directory. Use only
one run at a time. Without GitHub metadata, expected modes come from the
supplied summaries. A completely absent artifact cannot be inferred locally.
Both files are written before returning a nonzero status for incomplete or
failed results. The aggregator never executes commands from reports.

## Timing and reports

Run the focused Windows matrix in Command Prompt without redirecting stdout.

    py -3.13 ci\run.py --selection quick -- -q -k "test_node and test_len"
    echo %ERRORLEVEL%

The console prints the report path, local timestamps with UTC offset, stage
progress and elapsed seconds. Full subprocess output goes to disk. A long
install may be quiet until the stage ends. To watch one stage in another
PowerShell window, substitute the printed path and current job directory.

    Get-Content -LiteralPath '.ci-reports\RUN\00-py3.8-full-wheel\run.log' -Tail 15 -Wait

Each run creates a unique UTC-named folder in .ci-reports (ignored by Git).
Use --reports PATH before -- to choose a different parent. Dry runs write nothing.
Keep the summary and failing job logs when diagnosing a run. Review logs before
sharing as they can contain local paths, pip output and test data.

- summary.txt lists wall time, outcomes and cumulative stage durations sorted
  from longest to shortest. Setup, subprocess startup and cleanup are included.
  For comparisons use the same Python builds, pins and filters and distinguish
  cold and warm caches. This measures CI, not simulation performance.
- summary.json checkpoints every stage, including timestamps, elapsed seconds,
  failure stage, command exit codes on failure, selected pins, revision when
  available, wheel hash and pytest counts. Revision identifies HEAD only.
  Local edits may be present. Clock adjustments do not affect elapsed seconds.
- run.log in the run folder records shared build output. Each job has its own
  run.log, runtime.txt and, after expansion, dependencies.txt and pytest.xml.
  Runtime-only checks use unittest. Missing stages produce no corresponding files.
  The runner owns pytest's JUnit path. Do not pass --junitxml manually.
- Cleanup removes environments, never reports. Delete old run folders when
  no longer needed. A normal Ctrl+C attempts to finalize an interrupted report.
  A forced termination may leave the last JSON checkpoint marked running.

After modifying reporting, run the offline checks from the repository root.

    py -3.13 -m unittest discover -s ci -p "test_reporting.py"
    py -3.13 -m unittest discover -s ci -p "test_aggregate.py"
    py -3.13 -m unittest discover -s ci -p "test_matrix.py"

### Reading progress

Each start line shows its position in the plan. For example,
`[step 8/54] [job 1/6 | stage 6/9] Starting test dependencies` means
the first installation is on its sixth stage. Shared setup and final cleanup
only show the overall step. Blocked or skipped stages leave gaps so the
remaining numbers stay stable. Use the status summary for pass/fail counts.
Step counts do not predict elapsed time. Use the timing breakdown for that.

### Comparing source and wheel test inputs

Both installations use the checkout's setup.cfg and conftest.py. Wheel
validation loads the hook file directly while running outside the checkout.
Its pytest root is the installed package's parent so both modes generate
the same `nengo/...` node IDs. This preserves pytest-rng's normal handling
of seeds, RNGs and salts. Wheel collection excludes only the two modules
that need repository files, `tests/test_setup.py` and `tests/test_examples.py`
under nengo. Keep those checks in source validation.

For Basic and Full, `observations.json` records actual selected IDs, phase
results and timings, pytest and plugin versions, the ini fingerprint and
test-scoped seed values. Initial RandomState and effective Nengo rc settings
at call entry are fingerprinted. Inspect `parity` in `combined.json` for
differences by target. Timing pairs are ordered source then wheel.
A difference can mean a field is present on just one side. Check observed
counts and capture errors before interpreting empty lists. Skipped tests
may never enter the call phase. No evidence is collected for deselected
tests, arbitrary random number calls or subsequent configuration changes.
Differences are advisory. Paired observations with no shared test IDs
are incomplete evidence and fail aggregation.
