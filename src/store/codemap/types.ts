import type * as v from "valibot";
import type { codeSymbol, Locator } from "../../core/models.ts";
export const pageLimits = { tests: 100, findings: 20 };
export const EXTRACTION_REVISION = 10;
export const oversizedFile = "Note: file over 32 MiB skipped";
export type CodeSymbol = v.InferOutput<typeof codeSymbol>;
export type Repo = { id: string; root: string; role: string; openapi_files?: string[] };
export type Warning = {
  repo: string;
  path: string;
  line: number;
  reason: string;
  target?: string | null;
  kind?: string;
  node?: number;
};
export type Spec = {
  repo: string;
  path: string;
  title: string;
  line: number;
  assertions: string[];
  lines?: number[];
  visits: [url: string, pageObject: string][];
  controls: [string, Locator][];
  clicks: [label: string, pageObject: string][];
  apis: [kind: string, ref: string][];
};
export type Summary = { symbols: CodeSymbol[]; dependencies: string; specs?: Spec[]; notes?: string[] };
export type Indexed = {
  path: string;
  hash: string;
  lang: string;
  changes: number;
  summary: Summary;
  symbols: CodeSymbol[];
};
export type Scan = {
  missing: boolean;
  repo: Repo;
  head: string | null;
  tracked: boolean;
  files: Indexed[];
  warnings: Warning[];
  parsed: number;
  reused: number;
  generation: string;
};
export type Point = { repo: string; path: string; symbol: CodeSymbol; changes: number };
export type Graph = {
  nodes: Point[];
  edges: [number, number, string][];
  warnings: Warning[];
  seeds: Map<string, Seeds>;
};
export type Seeds = {
  pageObjects?: Set<string>;
  controls: Map<string, { control: Locator; handler: string; owner?: number }>;
  samples: Set<string>;
  frame: string;
  churn: number;
};
