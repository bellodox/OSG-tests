/**
 * Declarations, calls and imports found with Tree-sitter grammars (WebAssembly).
 * Grammar files come from `@vscode/tree-sitter-wasm` (MIT) and `tree-sitter-wasms` (Unlicense; underlying grammars are MIT).
 */
export interface TsDecl {
    name: string;
    kind: string;
    start: number;
    end: number;
    signature: string | null;
    bodyHash: string | null;
    calls: string[];
}
export interface TsImport {
    /**
     * `relative`: a name or path relative to the importing file (TypeScript style, Rust `mod`).
     * `module`: a dotted or backslash-separated name searched among known files by path suffix.
     * `file`: a path relative to the importing file, tried exactly and with each of `extensions` appended.
     */
    mode: 'relative' | 'module' | 'file';
    specifier: string;
    bindings: {
        local: string;
        imported: string;
    }[];
    extensions?: string[];
}
export type TsLanguage = 'typescript' | 'tsx' | 'javascript' | 'python' | 'go' | 'rust' | 'java' | 'csharp' | 'c' | 'cpp' | 'ruby' | 'php' | 'kotlin' | 'swift' | 'solidity';
/** Source suffixes the provider indexes, from the language table. */
export declare const sourceExtensions: string[];
export declare const languageOf: (relative: string) => TsLanguage | null;
export declare const isScript: (language: TsLanguage | null) => boolean;
export declare function treeSitterAvailable(): Promise<boolean>;
/** Release helper processes. Safe to call at any time; scans call it when they finish. */
export declare function closeParsers(): void;
/** Parse one file. Returns null when the grammar cannot be loaded, so the caller can fall back. */
export declare function parseWithTreeSitter(language: TsLanguage, text: string): Promise<{
    decls: TsDecl[];
    imports: TsImport[];
    recovered: boolean;
} | null>;
