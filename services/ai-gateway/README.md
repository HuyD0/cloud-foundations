# The AI gateway's service

The program that every model call from a few personal iPhone apps goes through. It checks that the caller is a
genuine install of the app, or the owner [testing from a computer](docs/GATEWAY.md#calling-it-from-a-computer)
when that is switched on, enforces spending limits, calls the model chosen for that feature without holding an API key, and
records the numbers of each call. It does not record what was asked or answered. The model can be Claude, one of
OpenAI's, one in Microsoft Foundry, or one of Google's Gemini models.

For the local installation see [Mac gateway delivery](../../local/gateway/DELIVERY.md).
It uses the same service code and separate release controls. The Azure installation uses these folders.

| Folder | What it is |
|---|---|
| [`ai-gateway-foundation/`](../../ai-gateway-foundation/README.md) | Its identity and address. Kept |
| [`ai-gateway/`](../../ai-gateway/README.md) | The container app, its settings, its table and its traces |
| `services/ai-gateway/` | The code that runs in that container |

Terraform makes the container app once. After that, a new version of the code goes live with `make deploy WHAT=services/ai-gateway`,
and Terraform leaves the image alone.

## Layout

| Path | What it holds |
|---|---|
| `service/` | The gateway: a FastAPI app, its Dockerfile and pinned packages |
| `dev/` | The same gateway for your own machine, answering from Ollama. Never in the image: [`docs/DEV.md`](docs/DEV.md) |
| `tests/` | Tests for the service. They run offline |
| `tools/deploy.sh` | What `make deploy` and `make rollback` run |
| `tools/scrub.py` | Fails if this folder holds an ID, an e-mail address, a home path or key-shaped text |
| [`docs/GATEWAY.md`](docs/GATEWAY.md) | What the service does, its settings, and what is unproven |
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Putting a new version live, and going back |
| [`service/README.md`](service/README.md) | The probes, and signing in to Anthropic and OpenAI |

## Commands

From the top folder. They need Python 3.12 and, for the image, Docker.

```shell
make check WHAT=services/ai-gateway     # the tests and the scrub, offline and without signing in
make plan WHAT=services/ai-gateway      # what is live, and what a deploy would put there
make -C services/ai-gateway run       # the service at http://127.0.0.1:8080
make -C services/ai-gateway dev       # the same, answering from Ollama on this Mac: docs/DEV.md
curl -i http://127.0.0.1:8080/healthz     # 204
```

Rules for changing it, for people and coding agents, are in [AGENTS.md](AGENTS.md).
