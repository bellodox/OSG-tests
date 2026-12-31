import type { Embedder } from '../../core/src/embedding.js';
/** Sentence-embedding model run locally through the optional @huggingface/transformers package (quantized ONNX, 384 dimensions). */
export declare const modelName = "Xenova/all-MiniLM-L6-v2";
/**
 * Loads the model. Only `download: true` (the embed command) may reach the network; every other command passes false,
 * so reading never writes and never fetches. Files are cached under `modelDirectory`.
 */
export declare function loadEmbedder(modelDirectory: string, download: boolean): Promise<Embedder & {
    close(): Promise<void>;
}>;
