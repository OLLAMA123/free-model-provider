# Free Model Provider

**One OpenAI-compatible Chat Completions API on localhost.**

SO THIS LOWK JUST RUNS KILO CODE MODELS WITHOUT THE HARNESS SO YOU GET THEIR FREE MODEL PROVIDER AND DOES THE SAME WITH OPENCODE JUST THAT OPENCODE NEEDS TO RUN OVER THE CLI SO THAT WILL STILL RUN IN THE BACKGROUND

![Animated demo showing free Kilo and OpenCode model discovery and a streamed Kilo reply through the local OpenAI-compatible API](docs/demo.gif)

## Quick start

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

## List free models and stream a chat completion

Copy a model ID from `/v1/models`. This example streams a reply from Kilo Gateway's free Nemotron model.

```sh
curl -s http://127.0.0.1:8787/v1/models
curl -sN http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "kilo/nvidia/nemotron-3.5-lightning:free",
    "messages": [{"role": "user", "content": "Reply with only OK."}],
    "stream": true
  }'
```

HTTP 429 means the selected cloud provider reached a usage limit. Check the `Retry-After` header when supplied.

The gateway restarts its OpenCode CLI bridge on the next OpenCode request if the process exits. If a request loses its connection to the bridge and returns HTTP 503 with `opencode_unavailable`, retry it to start a fresh bridge.

## Add a custom provider in Kilo Code

Open **Settings → Providers → Custom provider**. Choose **OpenAI Compatible**, enter the base URL and `local`, then select the models you want from the detected list. [Kilo provider setup](https://kilo.ai/docs/ai-providers/openai-compatible)

## Add a custom provider in OpenCode 2.x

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
