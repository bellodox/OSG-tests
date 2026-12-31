export function createProofVerifier(hashBytes: any): {
    (proof: any, limit?: {
        max: number;
        used: number;
        charge(n: any): void;
    }): {
        verified: boolean;
        bundle_id: any;
        capabilities: number;
        dependencies: number;
        claims: any;
        checker: string;
        context_refs_verified: boolean;
        estimated_checker_work: number;
    };
    createJournalChecker(): (rec: any) => void;
};
