![AuditFlow: a lightweight framework for reproducible, data-driven internal audits](./assets/readme/hero.svg)

**English** | [Русский](./README.ru.md)

AuditFlow turns internal audit engagement into a transparent project of structured files, reproducible analysis, linked evidence, workpapers, observations, and reports.
It is intended for auditors who want more control than a folder of Word and Excel files without introducing a large workflow system.

> **AuditFlow** does not replace TeamMate, AuditBoard, Pentana, or company systems for portfolio management.

## See it work

The repository includes a complete synthetic procurement audit. Its analysis is executed
in the test suite, its evidence links are validated, and its eight QMD documents are
rendered in the Quarto integration test.

![Reproduced procurement audit results and three linked observations](./assets/readme/procurement-proof.svg)

| Reproduced test result | Result |
| --- | ---: |
| Purchase orders released before approval | 38 candidates, 31 unresolved |
| Approval authority exceptions | 0 |
| Duplicate invoice and payment indicators | 8 invoice groups, 12 payment groups, 3 unresolved |
| Split-purchase indicators | 12 candidate groups, 6 unresolved |

Explore the
[analysis script](./examples/procurement_audit/04_evidence/02_raw_data/scripts/procurement_analysis.py),
[workpapers](./examples/procurement_audit/05_workpapers), and
[generated report](./examples/procurement_audit/07_reporting/report.qmd).

## Start with the example

Requirements: Python 3.11+ and [Quarto](https://quarto.org/) for QMD preview and rendering.

```bash
git clone https://github.com/Kirk-KV/auditflow.git
cd auditflow
pip install -e ".[analysis]"

cd examples/procurement_audit
auditflow status
auditflow validate
quarto preview 07_reporting/report.qmd
```

The analysis extra installs the Python dependencies used by the bundled example. Quarto is
a separate application and must be available as `quarto` on `PATH`.

Create a new audit project:

```bash
auditflow init "C:/Audits/2026-001_procurement"
cd "C:/Audits/2026-001_procurement"
auditflow
```

**For daily work**, open the audit folder in VS Code and press **Ctrl+Shift+B**.
Choose **Continue** for the suggested next step or **Tasks → Run Task → AuditFlow 01**
to link evidence or record a question from the active workpaper. The same menu opens
with `auditflow` in a terminal. After updating the package, run
[`auditflow upgrade`](./docs/vscode_cli.md#everyday-use) once inside an existing audit.

Create the same workspace with Russian document templates:

```bash
auditflow init "C:/Audits/2026-001_procurement" --language ru
```

The selected language is stored in `00_admin/settings.yml`. YAML keys, identifiers,
statuses, folder names, and CLI commands remain language-neutral and use the existing
English contract.

AuditFlow creates the staged workspace. The auditor edits its YAML and QMD files between
commands. Follow the [user journey](./docs/user_journey.md) for the complete first audit.

## How it works

![AuditFlow lifecycle from initial data through planning, testing, observations, reporting, feedback, and archive](./assets/readme/workflow.svg)

```text
Risk -> Control -> Test -> Evidence -> Result -> Observation -> Action -> Report
```

The workflow is decision-oriented rather than form-oriented:

1. Planning identifies what matters and why.
2. The audit program connects significant risks, controls, and planned tests.
3. Workpapers document the procedure, linked evidence, result, and conclusion.
4. Observations are generated only from explicit workpaper proposals.
5. Reports and the archive are rebuilt from structured source artifacts.

Start with `auditflow doctor` and `auditflow init --interactive`. Inside the project,
run `auditflow status --details` and preview changes with `auditflow refresh --dry-run`.
Run `auditflow refresh` and open the board with `quarto preview audit_overview.qmd`.
Use `auditflow check --for report` before release. See the [CLI guide](docs/vscode_cli.md).

Use `auditflow review` for risk coverage and `auditflow evidence impact` before updating the
evidence baseline. The [review and reuse guide](docs/vscode_cli.md#review-and-reuse)
covers open requests, multiple workpaper links, Excel export and repeat audits.

Common commands:

```bash
auditflow create planning
auditflow create audit-program
auditflow create workpapers
auditflow create observations
auditflow create report
auditflow validate
```

Use `auditflow validate` during drafting and `auditflow validate --strict` before sharing final materials. Validation follows the chain from the risks in `initial_data.yml` through the planning decision, program, workpapers, and observations to the generated report and archive, and reports a report that was written before the observations last changed. It checks structural integrity and traceability; it does not provide an automated opinion on audit quality.

QMD documents can be previewed repeatedly with the Quarto extension in VS Code or `quarto preview`.

## Plain files, explicit relationships

AuditFlow keeps each engagement inspectable without a database or proprietary file format:

- **YAML** holds structured audit facts and relationships.
- **QMD / Markdown** holds narratives, professional judgment, and conclusions.
- **Python / SQL** keeps data analysis reproducible.
- **Quarto** previews and renders workpapers and reports.
- **Git**, when used, provides version history and manager review.

The core model stays deliberately small. Companies can extend schemas, templates, validation rules, styling, and review processes without making enterprise governance fields mandatory for every user. See the
[project structure](./docs/project_structure.md),
[workflow](./docs/workflow.md), and
[customization guide](./docs/customization.md).

## Traceable evidence

Raw evidence is ignored by Git by default and generated outputs are stored separately.
Workpapers use ordinary Markdown links to the local files supporting their conclusions:

```markdown
[Test output](../04_evidence/99_generated/T001_result.csv)
```

`auditflow validate` checks those local links together with schemas, IDs, and artifact
relationships. Teams that need change detection can also maintain a SHA-256 manifest:

```bash
auditflow evidence refresh
auditflow evidence status
```

A fingerprint detects a local file change. It does not prove provenance, completeness, or authenticity and does not replace secure evidence storage. See
[reproducible data analysis](./docs/data_analysis.md) for the working conventions.

## Optional AI

AI assistance is disabled by default. AuditFlow supports local models through [Ollama](https://ollama.com/), OpenAI-compatible APIs, and Anthropic's Claude API.
Qwen3 8B is the local demonstration model, not a framework requirement.

```bash
ollama pull qwen3:8b
auditflow ai review-audit-program --dry-run
auditflow ai draft-observation WP-C-001 --dry-run
auditflow ai review-observation OBS-001 --dry-run
```

AI tasks receive selective context and write responses to separate sidecar files. Raw evidence is excluded by default, and company policy controls approved providers, destinations, models, classifications, confirmation, and retention. Model comments remain advisory. See [LLM integration](./docs/llm_integration.md) for setup and the security model.

## Optional Git review

AuditFlow works without Git. A team that needs version history and manager approval can store the same plain-file project in a private GitLab, Azure DevOps, GitHub Enterprise, or another approved service. Protected branches and pull or merge requests then provide comments, approvals, and safe reverts without changing the AuditFlow core.

Raw evidence remains outside the repository; only approved source artifacts and, when used, the evidence manifest are versioned. See
[Git collaboration](./docs/git_collaboration.md) for the concise setup.

## Scope

AuditFlow is currently an alpha-stage engagement framework. It is best suited to an auditor or a small team working on data-heavy audits.

Current boundaries:

- validation checks structure and traceability, not evidence sufficiency or conclusion quality;
- long-term action tracking is outside the scope at the moment (should remain in a company system);
- access control and electronic sign-off are not part of the model;
- external AI availability, model capabilities, cost, and data handling depend on the company-approved provider configuration;
- sensitive-data scanning is pattern-based and cannot prove that a prompt is safe.

These boundaries keep the default workflow lightweight. They do not prevent a company from adding stricter schemas, controls, templates, or review requirements.

## Documentation

- [User journey](./docs/user_journey.md)
- [Audit workflow](./docs/workflow.md)
- [Methodology principles](./docs/methodology.md)
- [Project structure](./docs/project_structure.md)
- [Reproducible data analysis](./docs/data_analysis.md)
- [VS Code and CLI](./docs/vscode_cli.md)
- [Customization](./docs/customization.md)
- [LLM integration](./docs/llm_integration.md)
- [Git collaboration](./docs/git_collaboration.md)

## Development

```bash
pip install -e ".[analysis,test]"
python -m pytest -q
```

Contributions should preserve the separation between source evidence and generated output, keep examples synthetic, and update documentation when commands or source-of-truth files change.
See [CONTRIBUTING.md](./CONTRIBUTING.md).

AuditFlow is released under the [MIT License](./LICENSE).
