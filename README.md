# foundry-handwritten-docs

Local proof of concept for extracting handwriting with Document Intelligence and Foundry, reviewing literal transcriptions, and safely replacing eligible ink with typed text.

> [!NOTE]
> This is a personal project, shared as is to help others. It is not an official Microsoft
> product and is not supported by Microsoft. Review and test it before using any part of it
> in your environment. See [docs/SUPPORT.md](docs/SUPPORT.md).

## Overview

<!-- Keep this section: a few lines on what the project does and for whom. The details go in
     docs/architecture.md. -->

Scanned forms and engineering sheets often mix printed text with handwriting. This project
tests how Azure Document Intelligence and a vision model in Microsoft Foundry read that
handwriting, and replaces it with typed text only where that is provably safe:

- **Local CLI** (`src/handwritten_docs/`): `inspect`, `analyze`, `review-report`, `export` and
  `document` stages. It works offline on recorded recognition evidence, binds every approval to the
  exact source and proposal, keeps signatures, drawings and overlapping ink unchanged, and writes a
  separate derived PDF. See [docs/handwriting-poc.md](docs/handwriting-poc.md).
- **Side-by-side reader** (`handwritten_docs.reader`): a local page with each scan next to its typed copy,
  scrolling together, where a person corrects and approves one line at a time. See [the guide](docs/handwriting-poc.md#side-by-side-reader).
- **No real documents in git:** only synthetic fixtures; real files and outputs stay in the
  ignored `local-data/` and `artifacts/` folders. Live Azure processing is separately gated.

## Quick start

<!-- Keep this section: the few commands that take a new user from a clone to a first
     preview or deployment, each with where it runs. The full walkthrough stays in
     docs/getting-started.md. -->

Run the synthetic demonstration (**PowerShell, workstation**, repository root):

```powershell
py -3.13 -m venv .venv
$env:PIP_INDEX_URL = 'https://packagefeedproxy.microsoft.io/pypi/simple/'
.venv\Scripts\python -m pip install --require-hashes -r requirements-dev.lock
.venv\Scripts\python -m pip install --no-deps --no-build-isolation -e .
.venv\Scripts\python -m handwritten_docs.demo --output artifacts\synthetic-input
.venv\Scripts\python -m handwritten_docs analyze artifacts\synthetic-input\synthetic.pdf --pages 1 --evidence artifacts\synthetic-input\evidence.json --output artifacts\synthetic-run
.venv\Scripts\python -m handwritten_docs review-report artifacts\synthetic-input\synthetic.pdf --analysis artifacts\synthetic-run\analysis.json --output artifacts\synthetic-run
```

Then open `artifacts\synthetic-run\report.html`. Review and export are in
[docs/handwriting-poc.md](docs/handwriting-poc.md).

## Contents

<!-- Keep this README short: the Overview and Quick start above, then this table of contents of
     the pages. Background, how-tos and long explanations go in docs/, one page per topic. -->

**Use it**

| Page | What it covers |
|---|---|
| [docs/handwriting-poc.md](docs/handwriting-poc.md) | **Local PoC:** offline CLI, synthetic demonstration, evidence/review formats, safety gates and cloud authorization prerequisites |
| [docs/handwriting-azure.md](docs/handwriting-azure.md) | Minimal opt-in azd/Bicep recognition resources, one environment RG, Entra roles and workstation-only public access |
| [docs/getting-started.md](docs/getting-started.md) | **Start here** for the infrastructure: local tenant files, a first environment and preview, profiles, adding resources, tests |
| [docs/architecture.md](docs/architecture.md) | The conventions layer, profiles, network, naming contract, extension points |
| [docs/configuration.md](docs/configuration.md) | Profiles, environment values, preflight, expert overrides, resource naming |
| [docs/deployment.md](docs/deployment.md) | Prerequisites and roles, prepare → validate → deploy, Bastion access, cost and teardown |
| [docs/modules.md](docs/modules.md) | The module catalog and its lifecycle scripts |
| [docs/security.md](docs/security.md) | Public exceptions, private DNS, monitoring access, break glass |
| [docs/ci-cd.md](docs/ci-cd.md) | CI, PR rules, public logs and the repository settings |
| [docs/ci-deployment.md](docs/ci-deployment.md) | Pull request deployments into throwaway environments |
| [docs/supply-chain.md](docs/supply-chain.md) | Approved feeds, hash locks and the stricter 8-day Python package gate |
| [docs/database.md](docs/database.md) | Database changes: migration, backup, way back |
| [docs/SUPPORT.md](docs/SUPPORT.md) | Questions, bugs, and what support to expect |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | Changes |
| [docs/template.md](docs/template.md) | What the template contains and how a new project is set up |

**Contribute**

Every change starts with an issue, gets its own `<type>/<issue>-<slug>` branch, and reaches
`main` only through a PR that closes the issue.

| Page | What it covers |
|---|---|
| [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md), [docs/CODE_OF_CONDUCT.md](docs/CODE_OF_CONDUCT.md) | How to contribute |
| [.github/copilot-instructions.md](.github/copilot-instructions.md), [.github/instructions/](.github/instructions/) | The full rules, for people and AI coding assistants, and the per-language ones |
| [docs/decisions/](docs/decisions/) | Decision records |
| [.github/SECURITY.md](.github/SECURITY.md) | Reporting a vulnerability |

## License

[MIT](LICENSE)
