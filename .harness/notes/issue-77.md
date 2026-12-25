# Issue #77: Let make lake include sample experiment events

## Ajay

## Round 0: implementer

- The sample is the hand-worked fixture (decided). `make lake` runs `landing.py sample` before generating, so a refusal writes nothing and generate only fills the days without a file.
- A header-only batch counts as the generator's only as `batch-0001.csv` with the generator's exact bytes (CRLF). An app batch with those bytes can't be told apart; it holds no events.
- `make run` never includes the sample: `services.sh` passes `EXPERIMENTS=` to `lake-build`. No test covers that line (it needs `make run`).
- [for Ajay] Once added, the sample stays until the data is wiped. If the app is pointed at the same folder afterwards, its events for `pricing_button_text` are counted together with the sample's. README and ADR-0009 say so.
