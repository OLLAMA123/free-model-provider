import { Plugin } from "@opencode/plugin";

async function freeModels(ctx) {
  const { data } = await ctx.model.list();
  return data.filter((model) =>
    model.providerID === "opencode" &&
    model.enabled &&
    model.type === "chat" &&
    /^(?:[a-z0-9._-]+-free|big-pickle)$/.test(model.id) &&
    model.cost.length > 0 &&
    model.cost.every((tier) => tier.input === 0 && tier.output === 0)
  );
}

export default Plugin.define({
  id: "free-model-provider",
  async setup(ctx) {
    const token = process.env.FREE_MODEL_PROVIDER_TOKEN;
    const portFile = process.env.FREE_MODEL_PROVIDER_PORT_FILE;
    if (!token || !portFile || !ctx.experimental?.generate?.text) {
      throw new Error("Free Model Provider requires OpenCode's experimental text API.");
    }
    const server = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      idleTimeout: 125,
      async fetch(request) {
        if (request.headers.get("Authorization") !== `Bearer ${token}`) {
          return new Response(null, { status: 401 });
        }
        const path = new URL(request.url).pathname;
        if (request.method === "GET" && path === "/models") {
          return Response.json((await freeModels(ctx)).map((model) => ({
            id: model.id,
            name: model.name,
            context_length: model.limit.context,
            supported_parameters: [],
          })));
        }
        if (request.method !== "POST" || path !== "/generate") {
          return new Response(null, { status: 404 });
        }
        try {
          const { id, prompt } = await request.json();
          if (typeof prompt !== "string" || !(await freeModels(ctx)).some((model) => model.id === id)) {
            return Response.json({ message: "Select an available OpenCode free model." }, { status: 400 });
          }
          const reply = await ctx.experimental.generate.text({
            model: { providerID: "opencode", id },
            prompt,
          });
          return Response.json(reply);
        } catch (error) {
          const status = Number.isInteger(error?.status) && error.status >= 400 && error.status <= 599
            ? error.status : 502;
          return Response.json({
            message: status === 502 ? "OpenCode text generation failed." : error.message,
            code: status === 429 ? "provider.free-limit" : "opencode_error",
            retryAfterMs: error?.retryAfterMs,
          }, { status });
        }
      },
    });
    try {
      await Bun.write(portFile, String(server.port));
    } catch (error) {
      server.stop(true);
      throw error;
    }
    return () => server.stop(true);
  },
});
