/**
 * On-Device Gemma WebGPU Worker (Gemma 3 270M / Gemma 3 1B / Gemma 4 E2B)
 * -----------------------------------------------------------------------
 * Runs 100% locally in the user's browser via WebGPU using @huggingface/transformers v4.
 * Model weights are cached once in browser storage; zero health data ever leaves the device.
 */

const CDN_URL = "https://cdn.jsdelivr.net/npm/@huggingface/transformers@4/dist/transformers.min.js";

const MODELS = {
  "gemma3-270m": {
    id: "onnx-community/gemma-3-270m-it-ONNX",
    label: "Gemma 3 270M",
    kind: "causal",
    dtype: "q4f16",
  },
  "gemma3-1b": {
    id: "onnx-community/gemma-3-1b-it-ONNX",
    label: "Gemma 3 1B",
    kind: "causal",
    dtype: "q4f16",
  },
  "gemma4-e2b": {
    id: "onnx-community/gemma-4-E2B-it-ONNX",
    label: "Gemma 4 E2B",
    kind: "gemma4",
    dtype: "q4f16",
  },
};

let transformersLib = null;
let loadedKey = null;
let generator = null;  // for Gemma 3 pipeline
let processor = null;  // for Gemma 4
let model = null;      // for Gemma 4
let loadingPromise = null;

async function ensureLoaded(modelKey = "gemma3-1b") {
  const spec = MODELS[modelKey] || MODELS["gemma3-1b"];
  if (loadedKey === modelKey && (generator || model)) return spec;
  if (loadingPromise) return loadingPromise;

  loadingPromise = (async () => {
    if (typeof navigator === "undefined" || !navigator.gpu) {
      throw new Error(
        "WebGPU is not available in this browser. Use desktop Chrome/Edge 113+ with hardware acceleration enabled, or switch to Local Ollama / Instant Analytics Engine."
      );
    }

    // Clear previous model references when switching
    generator = null;
    processor = null;
    model = null;
    loadedKey = null;

    self.postMessage({
      type: "status",
      state: "loading",
      progress: 2,
      message: "Loading Transformers.js v4 runtime...",
    });

    if (!transformersLib) {
      transformersLib = await import(CDN_URL);
    }

    const fileProgress = new Map();
    const progress_callback = (info) => {
      if (info.status === "progress_total" && typeof info.progress === "number") {
        const pct = Math.max(5, Math.min(99, Math.round(info.progress)));
        self.postMessage({
          type: "status",
          state: "loading",
          progress: pct,
          message: `Caching ${spec.label} (${pct}%) — one-time download...`,
        });
      } else if (info.status === "progress" && info.file) {
        const loaded = info.loaded || 0;
        const total = info.total || 0;
        if (total > 0) {
          fileProgress.set(info.file, { loaded, total });
          let sumL = 0, sumT = 0;
          for (const v of fileProgress.values()) { sumL += v.loaded; sumT += v.total; }
          const pct = Math.max(5, Math.min(99, Math.round((sumL / sumT) * 100)));
          const fname = info.file.split("/").pop();
          self.postMessage({
            type: "status",
            state: "loading",
            progress: pct,
            message: `Caching ${spec.label}: ${fname} (${pct}% · ${(sumL / 1e6).toFixed(0)} / ${(sumT / 1e6).toFixed(0)} MB)...`,
          });
        }
      }
    };

    self.postMessage({
      type: "status",
      state: "loading",
      progress: 5,
      message: `Loading ${spec.label} (${spec.id}) on WebGPU...`,
    });

    if (spec.kind === "gemma4") {
      const { AutoProcessor, Gemma4ForConditionalGeneration } = transformersLib;
      processor = await AutoProcessor.from_pretrained(spec.id);
      model = await Gemma4ForConditionalGeneration.from_pretrained(spec.id, {
        dtype: spec.dtype,
        device: "webgpu",
        progress_callback,
      });
    } else {
      const { pipeline } = transformersLib;
      generator = await pipeline("text-generation", spec.id, {
        dtype: spec.dtype,
        device: "webgpu",
        progress_callback,
      });
    }

    loadedKey = modelKey;
    self.postMessage({
      type: "status",
      state: "ready",
      modelKey,
      progress: 100,
      message: `${spec.label} ready on WebGPU (100% on-device)`,
    });
    return spec;
  })();

  try {
    return await loadingPromise;
  } finally {
    loadingPromise = null;
  }
}

self.onmessage = async (e) => {
  const { type, modelKey, systemPrompt, question, reqId } = e.data;

  try {
    if (type === "load") {
      await ensureLoaded(modelKey || "gemma3-1b");
      return;
    }

    if (type === "generate") {
      const spec = await ensureLoaded(modelKey || "gemma3-1b");
      const { TextStreamer } = transformersLib;

      let fullText = "";
      if (spec.kind === "gemma4") {
        const messages = [
          { role: "user", content: [{ type: "text", text: `${systemPrompt}\n\nUser question: ${question}` }] },
        ];
        const prompt = processor.apply_chat_template(messages, {
          enable_thinking: false,
          add_generation_prompt: true,
        });
        const inputs = await processor(prompt);
        const streamer = new TextStreamer(processor.tokenizer, {
          skip_prompt: true,
          skip_special_tokens: true,
          callback_function: (chunk) => {
            fullText += chunk;
            self.postMessage({ type: "token", reqId, chunk, fullText });
          },
        });
        await model.generate({ ...inputs, max_new_tokens: 512, do_sample: false, streamer });
      } else {
        const messages = [
          { role: "user", content: `${systemPrompt}\n\nUser question: ${question}` },
        ];
        const streamer = new TextStreamer(generator.tokenizer, {
          skip_prompt: true,
          skip_special_tokens: true,
          callback_function: (chunk) => {
            fullText += chunk;
            self.postMessage({ type: "token", reqId, chunk, fullText });
          },
        });
        const out = await generator(messages, {
          max_new_tokens: 512,
          do_sample: false,
          streamer,
        });
        if (!fullText && out?.[0]?.generated_text) {
          const gen = out[0].generated_text;
          fullText = Array.isArray(gen) ? (gen.at(-1)?.content || "") : String(gen);
        }
      }

      self.postMessage({ type: "done", reqId, fullText: fullText.trim() || "(No output generated)" });
    }
  } catch (err) {
    self.postMessage({
      type: "error",
      reqId,
      message: err?.message || String(err),
    });
  }
};
