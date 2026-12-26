# VSCode And CLI

AuditFlow uses VSCode as a practical audit workspace and the CLI as the command layer.

The command set is intentionally small. Commands should create or refresh artifacts; they should not replace audit judgment.

## Everyday use

Run `auditflow doctor` to check the local tools, then `auditflow init --interactive` for a guided start.
Open the audit folder in VS Code, save your edits and press **Ctrl+Shift+B**.
Choose **Continue** or any other action. If you already have a default build task, use
**Tasks → Run Task → AuditFlow 00**. Choose **AuditFlow 01** for actions on the active file.

In a terminal run `auditflow` to open the menu or start a new project. Use arrow keys,
Enter, Esc to go back and Q to exit. Basic terminals accept numbers, 0 to go back and
`/cancel` inside forms. Explicit commands remain available for scripts.

- Add a risk and decide whether to include it. Forms assign IDs and link controls and tests.
- Navigate from a workpaper to its procedure, risk, observations or evidence. If the
  `code` command is unavailable, the menu prints the path and line number.
- On a workpaper, select an existing file in `04_evidence` or copy one into a category
  and insert a relative link. Existing files and the evidence manifest stay untouched.
  Questions inherit the document ID. Recording a request does not send anything.
- **Prepare several documents** previews the files together, including updates to existing
  documents. Manual sections remain editable. Bundles do not record milestone dates.
  Individual creation actions still record their usual events.

After updating the source, run `python -m pip install -e .` from the repository using the
same environment. In an existing audit, run `auditflow upgrade --dry-run` to preview and
`auditflow upgrade` to confirm. This adds missing tasks, snippets, settings, schemas and
a question register if absent. Replaced files are backed up in `.vscode/.auditflow-backups/`.

Use `auditflow menu --file initial_data.yml` for file actions. Preview a bundle with
`auditflow prepare fieldwork --dry-run`. Without `--dry-run`, the command writes immediately.
Other targets are `discussion`, `report`, `review` and `archive`.

```bash
auditflow status --details
auditflow refresh --dry-run
auditflow refresh
quarto preview audit_overview.qmd
auditflow check --for fieldwork
auditflow check --for report
auditflow check --for archive
```

Use `auditflow overview` to rebuild just the linked overview. Its contents are generated.
Conclusion counts reflect edits to the template. Audits without findings need no placeholder
observations. The detailed status and overview compare evidence if a manifest exists.
The fieldwork check covers planning and the program. Report checks include workpapers,
proposals, observations, evidence, unfilled sections, draft notices and stale data.
Archive checks include the audit story. Errors return exit code 1. Add `--strict` to fail on warnings.

Refresh updates planning tables, the program view, tracked workpaper titles, existing observation
links, report and archive sections and the overview. It leaves the program YAML, new procedures,
workpaper bodies, new observations, timeline and evidence baseline to explicit commands.
Preview changes with `--dry-run` on init, refresh, create, feedback, timeline refresh and evidence
refresh. Previews of individual generators exclude administrative timeline events.

Move first-run suggestions from `pending_risks` to `included_risks` or `excluded_risks`.
Each recommended test can supply an ID, a risk, an optional control and a test objective.
For multiple tests of the same risk and control, supply distinct IDs such as `T-001` and `T-002`.
The program keeps existing IDs, references and refinements. Ambiguous assignments and unmatched
old procedures require reconciliation before writing.

The report uses planning scope with initial scope as fallback. Adjust actual coverage in
`07_reporting/actual_scope.yml` alongside the report. Each of `in_scope`, `out_of_scope` and
`rationale` accepts a list. Use `null` to inherit and `[]` to clear. Refresh to see the three
stages of scope in the archive.

## Current Commands

```bash
auditflow --help
auditflow init <project>
auditflow status
auditflow create planning
auditflow create audit-program
auditflow create workpapers
auditflow create observations
auditflow create report
auditflow feedback request
auditflow feedback summary
auditflow create archive
auditflow evidence status
auditflow evidence refresh
auditflow ai status
auditflow ai draft-observation <workpaper_ref>
auditflow ai review-observation <observation_id>
auditflow ai review-audit-program
auditflow validate
auditflow validate --strict
```

AI commands are optional and disabled by default in new projects.

Commands `auditflow evidence status` and `auditflow evidence refresh` are also optional; use
them when the team enables Git review of evidence fingerprints.

## `auditflow init`

Creates a new audit project.

```bash
auditflow init "C:/Audits/2026-001_procurement"
```

Russian document templates:

```bash
auditflow init "C:/Audits/2026-001_procurement" --language ru
```

The selection is stored in `00_admin/settings.yml`. Existing projects without this file continue to use English templates.

Optional styling arguments:

```bash
auditflow init "C:/Audits/2026-001_procurement" \
  --brand-css "C:/AuditFlowBrand/brand.css" \
  --report-css "C:/AuditFlowBrand/report.css"
```

Environment variable alternatives:

```powershell
[Environment]::SetEnvironmentVariable("AUDITFLOW_BRAND_CSS", "C:\AuditFlowBrand\brand.css", "User")
[Environment]::SetEnvironmentVariable("AUDITFLOW_REPORT_CSS", "C:\AuditFlowBrand\report.css", "User")
```

## `auditflow status`

Shows current stage completion and the next recommended command.

```bash
auditflow status
```

## `auditflow create planning`

Creates:

```text
01_planning/planning_document.qmd
01_planning/planning_decision.yml
```

Fill in `planning_decision.yml`, including `controls[].planning_approach`, then
rerun the command to refresh the risk, control, and test tables in the planning
document. In a customized legacy document, add an `AUTO:PLANNING_APPROACH`
START/END comment pair where the tables should appear.

## `auditflow create audit-program`

Creates or updates:

```text
03_audit_program/audit_program.yml
03_audit_program/audit_program.qmd
```

The command reads `01_planning/planning_decision.yml`. Edit hypotheses and test
procedures in the program YAML, then rerun without `--overwrite` to refresh
the QMD table and preserve those fields. For a custom QMD, add an
`AUTO:AUDIT_PROGRAM` START/END comment pair where the table should appear.

Rerunning `auditflow create audit-program` updates fields that still match the last planning
values. If both documents changed a field, the program keeps the auditor's wording and the
command reports the test ID and field. New tests, updates and conflicting edits return the
program to draft. Preview with `--dry-run` and run `auditflow refresh` after applying changes
to update linked documents.

The generated `planning_baseline` section stores the last planning values by test ID. On the
first run in older projects the command fills blanks and flags differences in populated fields.
To resume inheritance, remove the field key from the program row and rerun the command.
Once a baseline exists, clearing the text while keeping the key counts as a manual edit.

## `auditflow create workpapers`

Creates one workpaper per audit program row:

```text
05_workpapers/WP-*.qmd
```

Rerunning keeps workpaper bodies and auditor-edited titles in new templates.
On legacy workpapers without `generated_title`, this command replaces the title.
Use `refresh` to leave legacy titles alone. Use `--overwrite` only to recreate the whole workpaper.

## `auditflow create observations`

Creates observation YAML files from completed workpaper observation proposal blocks:

```text
06_observations/OBS-*.yml
```

The workpaper proposal supplies the title when an observation is first created.
Edit the title in the observation YAML as the finding develops. Rerunning
refreshes linked audit program fields and preserves the title, severity,
narrative, and management action plan. Use `--clean-stale` to remove observations
whose source no longer proposes one. `--overwrite` recreates the observation
from its sources and discards manual edits.

Useful options:

```bash
auditflow create observations --verbose
auditflow create observations --clean-stale
```

## `auditflow create report`

Creates or updates:

```text
07_reporting/report.qmd
```

The generated report references:

```text
../styles/report.css
```

The observation fields `criteria`, `condition`, `cause`, `risk_effect`, and
`recommendation` support Markdown. Use a YAML literal block (`|`) for
multi-line text and lists.

## `auditflow feedback request`

Creates feedback request text files and response YAML templates:

```bash
auditflow feedback request
auditflow feedback request --include-sponsor --response-due-date 2026-04-15
```

## `auditflow feedback summary`

Creates:

```text
08_feedback/feedback_summary.qmd
```

## `auditflow create archive`

Creates or updates:

```text
09_archive/audit_story.qmd
```

## `auditflow evidence`

`auditflow evidence refresh` creates or updates the optional `04_evidence/evidence_manifest.yml`; `auditflow evidence status` compares local evidence with it. Evidence contents remain outside Git; see `git_collaboration.md` for the review workflow.

## `auditflow ai`

Shows the effective company policy, destination, model, project classification, and provider availability:

```bash
auditflow ai status
```

Available review and drafting commands:

```bash
auditflow ai draft-observation <workpaper_ref> --dry-run
auditflow ai review-observation <observation_id> --dry-run
auditflow ai review-audit-program --dry-run
```

Remove `--dry-run` only after reviewing the source manifest and preflight findings. A dry run does not contact the provider or create output.

AI output is written separately under `ai_outputs/`; source workpapers, observations, and the audit program are not overwritten. Audit-program review excludes `test_script` and does not assess test executability. See `llm_integration.md` for setup and company-policy controls.

## `auditflow validate`

`auditflow validate` checks project structure, schemas, unique IDs, links between the program and observations, and local Markdown links from workpapers into `04_evidence`.

It also checks both ends of the traceability chain. At the start, risks in `01_planning/planning_decision.yml` must come from `initial_data.yml`, and every audit program row must test a risk the planning decision included. At the end, `07_reporting/report.qmd` and `09_archive/audit_story.qmd` must still contain their `AUTO` markers, and their recorded generation stamp must match the current `06_observations`. A report written before the observations last changed is reported as out of date.

Use `auditflow validate --strict` before final sharing. Strict mode requires at least one valid evidence link per workpaper, adds finalization-oriented checks, and treats warnings as failures. Other local and external links are ignored. Neither mode confirms audit quality, evidence sufficiency, or the correctness of conclusions.

## Rendering QMD Documents

QMD documents are previewed and rendered using the standard Quarto extension in VS Code. While editing a document, use the Quarto Preview button or run:

```bash
quarto preview 07_reporting/report.qmd
```

To create a standalone rendered output, run:

```bash
quarto render 07_reporting/report.qmd
```

Replace the path with the QMD document you are working on. Quarto must be installed and available on `PATH`; AuditFlow does not require a separate rendering workflow.

Generated QMD files load shared HTML settings from `styles/quarto-html.yml`.
AuditFlow does not create a Quarto project, so rendering temporary files stay
in the local system temp directory. This also avoids known project-cache
problems on some Windows network and DFS drives.

For an audit created by an older AuditFlow version:

1. Delete `_quarto.yml`.
2. Add `styles/quarto-html.yml` from the current project template.
3. Add this to the front matter of each QMD:

```yaml
metadata-files:
  - ../styles/quarto-html.yml
```

## VS Code tasks and snippets

Tasks are numbered and use the audit language. **Show project problems** sends diagnostics
to the Problems panel. Type `af-` and use Ctrl+Space to insert YAML snippets for risks,
controls, tests, actions and questions, or QMD snippets for evidence links, analysis
and observation proposals. Check IDs and indentation when inserting snippets by hand.

## Review and reuse

These commands run locally. Existing projects can add the optional files below without
running initialization again.

### Track requests

Use `00_admin/open_items.yml` to collect questions throughout the engagement.

```yaml
open_items:
  - id: Q-003
    related_to: WP-C-001
    question: Who approved the urgent order?
    requested_from: Procurement
    requested_at: "2026-09-01"
    due_date: "2026-09-05"
    status: waiting
```

Run `auditflow questions` for all unresolved items or `auditflow questions --for Procurement`
for one recipient. No messages are sent. Use `open`, `waiting` or `resolved`. You can add a
`resolution`. Dates and recipient are optional. Items become overdue the day after their due
date. Status shows counts and the overview includes request text. Check it before sharing.

### Link observations and workpapers

Keep using `proposed_observation` for one proposal. For several findings, replace it in
the workpaper proposal section with a list. Retain any existing observation ID.

```yaml
proposed_observations:
  - id: OBS-001
    title: Orders released before approval
  - id: OBS-002
    title: Missing exception register
```

Run `auditflow create observations` and refine the wording in the observation files.
To cite additional papers, set `supporting_workpapers: [WP-C-002, WP-C-003]` in the
observation YAML. Propose each ID only once. The primary workpaper supplies risk and test
metadata and workpaper context for AI. The overview, report and archive include the
additional references after refresh.

### Assess changes

Run `auditflow review` to see tests by risk, completed conclusions, distinct evidence links,
findings, exclusions, questions and validation issues. Completion counts cannot establish
the quality of a conclusion. In a Git repository, `auditflow review --since HEAD` compares
the working copy with the latest commit. A tag or commit SHA also works. The comparison
uses record IDs for structured data and lists changed workpapers, scripts and report files.

Run `auditflow evidence impact` **before** accepting a new evidence baseline. It compares
file hashes and follows local Markdown links through workpapers to observations and the
report. For derived files, list inputs by output in `00_admin/evidence_dependencies.yml`
using paths relative to `04_evidence`.

```yaml
99_generated/exceptions.csv:
  - 02_raw_data/orders.csv
  - 02_raw_data/approvals.csv
```

Scripts are never executed. Undocumented dependencies cannot be inferred. Check unmatched
files as well before running `auditflow evidence refresh`.

### Export and reuse procedures

`auditflow export excel` writes program, observation and action sheets to
`07_reporting/audit.xlsx`. Use `--output path.xlsx` to choose another location and
`--overwrite` to replace an existing workbook. Excel edits stay in the workbook.
For older projects consider ignoring `/07_reporting/*.xlsx` in Git to keep exports local.

```powershell
auditflow library list
auditflow library apply approval-timing T-001 --dry-run
auditflow library apply approval-timing T-001
auditflow library save T-001 approvals --library ../procedures.yml
auditflow library apply approvals T-002 --library ../procedures.yml
```

Applying a procedure fills only blank objective, hypothesis and script fields in an
existing test. A changed program returns to draft. Bundled examples follow the project
language. Review wording for sensitive details before sharing a library.

```powershell
auditflow init ../audit-2027 --from . --dry-run
auditflow init ../audit-2027 --from .
```

Choose a new folder outside the old project. Set a new ID and period, review objectives,
notes and initial scope, then decide which risks to include. The file
`01_planning/previous_audit.yml` contains proposed controls and tests, questions to revisit,
and previous finding IDs, titles and paths relative to the old project. After creating a new
program, try `auditflow library apply T-001 T-002 --library 01_planning/previous_audit.yml`.
Old workpapers, raw data, conclusions, approvals and AI settings stay in the old project.
Use `--scripts` to include Python and SQL files from `04_evidence/02_raw_data/scripts`.
Check code and paths before use.
