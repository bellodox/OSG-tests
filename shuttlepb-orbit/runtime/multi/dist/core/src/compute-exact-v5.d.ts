export function verifyExactV5(text: any, hash: any): {
    format: string;
    head: string;
    records: ({
        id: any;
        type: string;
        props: {
            variables: any;
            factors: any;
            kind: any;
        } | {
            degree: number;
            kind: any;
        };
        links: never[];
    } | {
        id: any;
        type: string;
        props: {
            evidence: any;
            event: any;
            normalizer: any;
            event_weight: any;
            probability: any;
            kind: any;
            problem: any;
            verification: string;
        } | {
            bounds: any;
            parts: any;
            domain: any;
            evidence?: undefined;
            event?: undefined;
            normalizer?: undefined;
            event_weight?: undefined;
            probability?: undefined;
            kind: any;
            problem: any;
            verification: string;
        };
        links: {
            to: any;
            role: string;
        }[];
    })[];
    counts: {
        entries: number;
    };
    replayFiles: {};
};
