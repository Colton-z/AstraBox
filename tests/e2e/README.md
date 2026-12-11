# End-to-end suites

Every suite here drives real AstraBox code end to end. Unit tests live in
[`tests/unit/`](../unit/).

| Folder | What it runs against | Entry point |
|---|---|---|
| [`api/`](api/README.md) | A running deployment, through its HTTP API, with a real sandbox and model. Python, marked `e2e`, deselected from a plain `pytest`. | `scripts/e2e_live.sh` (`make e2e-live`) |
| [`ui/`](ui/README.md) | A running deployment, through the console in a real browser. The acceptance campaign: parallel and exclusive lanes over every Agent program. | `npm --prefix tests/e2e/ui run e2e` |
| [`browser/`](browser/README.md) | A stack the suite starts itself, or no backend at all: the happy-path diagnostic, the console layout gate across viewports (stubbed `/api`), the utilisation report and the public website. | `make e2e-browser`, `make test-layout`, `npm --prefix tests/e2e/browser run test:website` |
| [`contract/`](contract/README.md) | Nothing; it holds what the suites share: the frozen lane inventory (`suite-contract.json`), the per-engine profiles specs parametrize on and the one test budget every Playwright config reads. | `make check-e2e-collection` |

`ui/` and `browser/` are separate npm packages with their own lockfiles;
`make install-web` installs both.
