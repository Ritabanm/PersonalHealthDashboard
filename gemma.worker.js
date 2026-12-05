/**
 * Gemma 4 On-Device WebGPU Worker
 * -------------------------------
 * Runs onnx-community/gemma-4-E2B-it-ONNX (4-bit quantized) 100% locally
 * in the user's browser via WebGPU using @huggingface/transformers v4.
 * Model weights are cached locally in the browser; zero health data ever leaves the device.
 */

const CDN_URL = "https://cdn.jsdelivr.net/npm/@huggingface/transformers@4/dist/transformers.min.js";
const DEFAULT_MODEL = "onnx-community/gemma-4-E2B-it-ONNX";

let transformersLib = null;
let processor = null;
let model = null;
let loadedModelId = null;
let loadingPromise = null;

async function ensureLoaded(modelId = DEFAULT_MODEL) {
  if (model && processor && loadedModelId === modelId) return;
  if (loadingPromise) return loadingPromise;

  loadingPromise = (async () => {
    if (typeof navigator === "undefined" || !navigator.gpu) {
      throw new Error(
        "WebGPU is not available in this browser. Use desktop Chrome/Edge 113+ with hardware acceleration enabled, or switch to Local Ollama / Instant Analytics Engine."
      );
    }

    self.postMessage({
      type: "status",
      state: "loading",
      progress: 2,
      message: "Loading Transformers.js v4 runtime...",
    });

    if (!transformersLib) {
      transformersLib = await import(CDN_URL);
    }
    const { AutoProcessor, Gemma4ForConditionalGeneration } = transformersLib;
    if (!Gemma4ForConditionalGeneration) {
      throw new Error("Loaded Transformers.js version does not include Gemma4ForConditionalGeneration.");
    }

    self.postMessage({
      type: "status",
      state: "loading",
      progress: 5,
      message: `Loading processor for ${modelId}...`,
    });

    processor = await AutoProcessor.from_pretrained(modelId);

    self.postMessage({
      type: "status",
      state: "loading",
      progress: 8,
      message: `Downloading & caching ${modelId} (q4f16) to browser storage...`,
    });

    const fileProgress = new Map();
    model = await Gemma4ForConditionalGeneration.from_pretrained(modelId, {
      dtype: "q4f16",
      device: "webgpu",
      progress_callback: (info) => {
        if (info.status === "progress_total" && typeof info.progress === "number") {
          const pct = Math.max(8, Math.min(99, Math.round(info.progress)));
          self.postMessage({
            type: "status",
            state: "loading",
            progress: pct,
            message: `Downloading Gemma 4 weights (${pct}%) — cached once in browser...`,
          });
        } else if (info.status === "progress" && info.file) {
          const loaded = info.loaded || 0;
          const total = info.total || 0;
          if (total > 0) {
            fileProgress.set(info.file, { loaded, total });
            let sumL = 0, sumT = 0;
            for (const v of fileProgress.values()) { sumL += v.loaded; sumT += v.total; }
            const pct = Math.max(8, Math.min(99, Math.round((sumL / sumT) * 100)));
            const fname = info.file.split("/").pop();
            self.postMessage({
              type: "status",
              state: "loading",
              progress: pct,
              message: `Caching ${fname} (${pct}% · ${(sumL / 1e6).toFixed(0)} / ${(sumT / 1e6).toFixed(0)} MB)...`,
            });
          }
        }
      },
    });

    loadedModelId = modelId;
    self.postMessage({
      type: "status",
      state: "ready",
      progress: 100,
      message: "Gemma 4 E2B ready on WebGPU (100% on-device)",
    });
  })();

  try {
    await loadingPromise;
  } finally {
    loadingPromise = null;
  }
}

self.onmessage = async (e) => {
  const { type, modelId, systemPrompt, question, reqId } = e.data;

  try {
    if (type === "load") {
      await ensureLoaded(modelId || DEFAULT_MODEL);
      return;
    }

    if (type === "generate") {
      await ensureLoaded(modelId || DEFAULT_MODEL);
      const { TextStreamer } = transformersLib;

      // Embed system context inside the user turn for universal Gemma chat-template compatibility
      const messages = [
        {
          role: "user",
          content: [{ type: "text", text: `${systemPrompt}\n\nUser question: ${question}` }],
        },
      ];
      const prompt = processor.apply_chat_template(messages, {
        enable_thinking: false,
        add_generation_prompt: true,
      });
      const inputs = await processor(prompt);

      let fullText = "";
      const streamer = new TextStreamer(processor.tokenizer, {
        skip_prompt: true,
        skip_special_tokens: true,
        callback_function: (chunk) => {
          fullText += chunk;
          self.postMessage({ type: "token", reqId, chunk, fullText });
        },
      });

      await model.generate({
        ...inputs,
        max_new_tokens: 512,
        do_sample: false,
        streamer,
      });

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
