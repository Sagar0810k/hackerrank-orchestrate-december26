# Usage Report

Token and cost accounting for the final full-dataset run that produced the submitted `output.csv`.

| Provider | Model | Model calls | Input tokens | Output tokens | Estimated cost (USD) |
|---|---|---:|---:|---:|---:|
| none (deterministic investigator) | n/a | 0 | 0 | 0 | 0.00 |

- Total model calls: 0
- Total tokens (input + output): 0
- Average tokens per request (500 requests): 0.0
- Estimated total cost: $0.00
- Estimated cost per request: $0.0000
- Trace files counted: 500

The default investigator is deterministic stdlib Python: all arithmetic, retrieval, media hashing/text inspection, and validation run locally with no model provider calls. If an optional model callable is configured in a future run, its traces must record provider, model, input/output tokens per call, and this report must be regenerated from them.
