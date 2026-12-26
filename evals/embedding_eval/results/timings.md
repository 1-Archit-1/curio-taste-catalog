# Embedding CPU timings (#20)

- CPU: AMD Ryzen 9 6900HS with Radeon Graphics (16 logical cores)
- Generated: 2026-12-26 20:10 UTC
- Texts: 256 documents from inputs/pool.json (first 256 titles with a description); batch 32, max 512 tokens, one warm-up batch before timing
- `default` = onnxruntime's default thread count (all cores)

## Local models

| model | precision | size MB | load s | peak RSS +MB | ms/title t=1 | t=4 | default | cos vs fp32 mean | min |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| granite-r2 | fp32 | 607 | 0.48 | 1301 | 167.35 | 48.92 | 46.69 | - | - |
| granite-r2 | int8 | 161 | 0.28 | 882 | 91.84 | 29.71 | 22.37 | 0.96412 | 0.94573 |
| granite-small-r2 | fp32 | 197 | 0.22 | 724 | 43.5 | 13.63 | 12.99 | - | - |
| granite-small-r2 | int8 | 55 | 0.17 | 599 | 26.4 | 9.15 | 8.79 | 0.98601 | 0.97923 |
| embeddinggemma-300m | fp32 | 1256 | 1.3 | 1310 | 149.5 | 44.5 | 42.94 | - | - |
| embeddinggemma-300m | int8 | 331 | 1.02 | 2857 | 174.77 | 52.36 | 48.96 | 0.99357 | 0.98922 |

## Gemini (reference)

Skipped: Gemini returned HTTP 429

## Installed size of production runtime deps

| package | MB |
| --- | ---: |
| onnxruntime | 75.7 |
| tokenizers | 5.4 |
| numpy | 52.8 |
| **sum of the three** | **133.9** |

With transitive dependencies (flatbuffers 0.1, packaging 0.5, protobuf 1.4, huggingface-hub 3.4, click 0.5, filelock 1.2, fsspec 0.8, hf-xet 12.0, httpx2 0.4, anyio 0.6, idna 0.3, typing-extensions 0.2, httpcore2 0.3, h11 0.1, truststore 0.1, pyyaml 2.9, tqdm 0.2): 158.8 MB. Some of these may already be installed in production (e.g. numpy via pgvector).
