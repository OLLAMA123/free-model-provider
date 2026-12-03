# Free Model Provider

Use individual free Kilo and OpenCode cloud models through one OpenAI-compatible endpoint on your machine. The gateway discovers models at startup and routes each request to the selected model.

## Start

Requires Python 3.9+. Install [OpenCode CLI 2.3 or later](https://opencode.ai/docs/cli/) to add OpenCode models.

```sh
git clone https://github.com/OLLAMA123/free-model-provider.git
cd free-model-provider
python3 gateway.py
```

On macOS, you can double-click **Start Provider.command** instead. Keep the Terminal window open.

| Client setting | Value |
| --- | --- |
| API type | OpenAI Compatible (Chat Completions) |
| Base URL | `http://127.0.0.1:8787/v1` |
| API key if required | `local` |
| Model | Pick an exact ID from [the running catalog](http://127.0.0.1:8787/v1/models) |

Use `python3 gateway.py --list` for current IDs. To expose one model, start with `python3 gateway.py --only kilo/nvidia/nemotron-3.5-lightning:free`. Repeat `--only` to expose several. Use `--port 8788` if port 8787 is busy.

## Use it in Kilo Code

Open **Settings → Providers → Custom provider**. Choose **OpenAI Compatible**, enter the base URL and `local`, then select the models you want from the detected list. [Kilo provider setup](https://kilo.ai/docs/ai-providers/openai-compatible)

## Use it in OpenCode 2.x

Merge the provider below into your `opencode.json`, then select **Free Local → Nemotron Lightning** in `/models`. Add other models by mapping an alias to the exact `modelID` from the gateway's catalog. [OpenCode provider setup](https://opencode.ai/docs/providers/#custom)

```json
{
  "providers": {
    "free-local": {
      "name": "Free Local",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8787/v1",
        "apiKey": "local"
      },
      "models": {
        "nemotron": {
          "name": "Nemotron Lightning",
          "modelID": "kilo/nvidia/nemotron-3.5-lightning:free"
        }
      }
    }
  }
}
```

## How requests run

- **Kilo** uses the anonymous [Kilo Gateway API](https://kilo.ai/docs/gateway/authentication) directly. The selected model determines support for streaming, tools, and other capabilities.
- **OpenCode** runs one isolated headless process per gateway launch. A local plugin calls OpenCode's experimental text generation API directly. Requests skip agent tools and session history. Text-only responses arrive in one chunk for streaming clients. OpenCode controls free-tier availability and quota. [Plugin API](https://opencode.ai/docs/build/plugins/server/#generate-experimental) · [Free-tier docs](https://opencode.ai/docs/console/api/inference/#authentication)

The gateway listens on this machine. Prompts go to the selected cloud provider. Paid and automatic routing entries are excluded. Quota errors are returned to the client, with retry timing when available.

## Checks

Run `python3 -m unittest -v` for catalog filtering, request validation, and quota handling. The headless integration was checked with two independent prompts through one OpenCode process and a mock upstream. Live Kilo chat and streaming were verified at zero cost. OpenCode Free returned its upstream quota error.

Headless reference projects reviewed during development include [raksix/opencode-free-bridge](https://github.com/raksix/opencode-free-bridge) and [Fly143/OpenCode-Zen-free-api](https://github.com/Fly143/OpenCode-Zen-free-api).
