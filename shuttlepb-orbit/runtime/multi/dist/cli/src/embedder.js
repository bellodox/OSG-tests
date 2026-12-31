// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
import { OsgError } from '../../contracts/src/index.js';
/** Sentence-embedding model run locally through the optional @huggingface/transformers package (quantized ONNX, 384 dimensions). */
export const modelName = 'Xenova/all-MiniLM-L6-v2';
const dimension = 384;
/**
 * Loads the model. Only `download: true` (the embed command) may reach the network; every other command passes false,
 * so reading never writes and never fetches. Files are cached under `modelDirectory`.
 */
export async function loadEmbedder(modelDirectory, download) {
    const specifier = '@huggingface/transformers';
    let library;
    try {
        library = await import(specifier);
    }
    catch {
        throw new OsgError('UNSUPPORTED_OPERATION', 'Embeddings need the optional package @huggingface/transformers; see the README section on optional embeddings');
    }
    // Downloaded files are stored as <cacheDir>/<model>/..., the same layout the local-model reader expects, so one directory serves both.
    library.env.cacheDir = modelDirectory;
    library.env.localModelPath = `${modelDirectory}/`;
    library.env.allowLocalModels = true;
    library.env.allowRemoteModels = download;
    let extractor;
    try {
        extractor = await library.pipeline('feature-extraction', modelName, { dtype: 'q8' });
    }
    catch {
        throw new OsgError('UNSUPPORTED_OPERATION', 'Embedding model is not available; run osg embed to download it');
    }
    return {
        id: `${modelName}@q8`,
        dimension,
        async embed(texts) {
            const output = await extractor(texts, { pooling: 'mean', normalize: true });
            if (output.dims.length !== 2 || output.dims[0] !== texts.length || output.dims[1] !== dimension)
                throw new OsgError('INTERNAL', 'Unexpected embedding shape');
            return texts.map((_, i) => output.data.slice(i * dimension, (i + 1) * dimension));
        },
        async close() { await extractor.dispose?.(); }
    };
}
