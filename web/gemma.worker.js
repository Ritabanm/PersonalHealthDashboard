/**
 * Gemma 4 On-Device WebGPU Worker
 * -------------------------------
 * Runs onnx-community/gemma-4-E2B-it-ONNX (4-bit quantized) 100% locally
 * in the user's browser via WebGPU using @huggingface/transformers.
 * Model weights are cached locally in the browser; zero health data ever leaves the device.
 */

import {
  AutoProcessor,
  Gemma4ForConditionalGeneration,
  TextStreamer,
} from "https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.0.0-next.7";

const DEFAULT_MODEL = "onnx-community/gemma-4-E2B-it-ONNX";

let processor = null;
let model = null;
let loadedModelId = null;

async function ensureLoaded(modelId = DEFAULT_MODEL) {
  if (model && processor && loadedModelId === modelId) return;

  if (!navigator.gpu) {
    throw new Error("WebGPU is not available in this browser. Use Chrome/Edge 113+ or switch to Local Ollama / Instant Engine.");
  }

  self.postMessage({ type: "status", state: "loading", progress: 2, message: `Initializing ${modelId} on WebGPU...` });

  processor = await AutoProcessor.from_pretrained(modelId);
  model = await Gemma4ForConditionalGeneration.from_pretrained(modelId, {
    dtype: "q4f16",
    device: "webgpu",
    progress_callback: (info) => {
      if (info.status === "progress_total" && typeof info.progress === "number") {
        self.postMessage({
          type: "status",
          state: "loading",
          progress: Math.round(info.progress),
          message: `Downloading/caching Gemma 4 weights (${Math.round(info.progress)}%)...`,
        });
      } else if (info.status === "progress" && info.file && typeof info.progress === "number") {
        self.postMessage({
          type: "status",
          state: "loading",
          progress: Math.round(info.progress),
          message: `Loading ${info.file.split("/").pop()} (${Math.round(info.progress)}%)...`,
        });
      }
    },
  });

  loadedModelId = modelId;
  self.postMessage({ type: "status", state: "ready", progress: 100, message: "Gemma 4 E2B ready on WebGPU (100% on-device)" });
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
      const messages = [
        { role: "system", content: [{ type: "text", text: systemPrompt }] },
        { role: "user", content: [{ type: "text", text: question }] },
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

      self.postMessage({ type: "done", reqId, fullText });
    }
  } catch (err) {
    self.postMessage({
      type: "error",
      reqId,
      message: err?.message || String(err),
    });
  }
};
