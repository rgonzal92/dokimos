import { EXTRACTION_REVISION } from "../store/codemap/types.ts";
import { digest } from "./_files.ts";

export { changedFiles } from "./_files.ts";

export function sourceGeneration(scans: readonly { generation: string }[]) {
  return digest(JSON.stringify([EXTRACTION_REVISION, scans.map((scan) => scan.generation)]));
}
