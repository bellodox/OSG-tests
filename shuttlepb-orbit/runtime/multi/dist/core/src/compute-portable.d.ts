export function createPortableVerifier(hashBytes: any): {
    verifyPortableJournal: (text: any) => {
        format: string;
        head: any;
        records: any[];
        counts: {
            entries: number;
            exact_capabilities: number;
            numeric_families: number;
            numeric_sample_checks: number;
            assets: number;
            asset_bytes: number;
        };
        replayFiles: {};
    };
    verifyProofJournal: (text: any) => {
        format: string;
        head: string;
        records: ({
            id: any;
            type: string;
            props: {
                artifact_hash: any;
                capability_kind: any;
                verification: string;
                context_refs: any;
                proof_id?: undefined;
                claims?: undefined;
                capabilities?: undefined;
            };
            links: any;
        } | {
            id: any;
            type: string;
            props: {
                proof_id: any;
                verification: string;
                claims: any;
                capabilities: number;
                artifact_hash?: undefined;
                capability_kind?: undefined;
                context_refs?: undefined;
            };
            links: any[];
        })[];
        counts: {
            bundles: number;
            exact_claims: number;
        };
        replayFiles: {};
    };
    createJournalVerifier: () => {
        append: (text: any) => {
            format: string;
            head: any;
            records: any[];
            counts: {
                entries: number;
                exact_capabilities: number;
                numeric_families: number;
                numeric_sample_checks: number;
                assets: number;
                asset_bytes: number;
            };
            replayFiles: {};
        };
    };
};
