# Search comparison

14 hand-written questions with known evidence, some worded unlike the source on purpose. Written with `python scripts/evaluate_retrieval.py`.

| Method | Right answer first | In the first three | Mean reciprocal rank |
|---|---:|---:|---:|
| Keyword (BM25), the default | 12 of 14 | 12 of 14 | 0.86 |
| Local latent semantic | 11 of 14 | 11 of 14 | 0.80 |

MiniLM was not measured here. Install it with `pip install -e ".[semantic]"` and run this again.

The question set is small, so treat close results as equal.
