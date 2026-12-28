import { citations } from "../store/codemap/publish.ts";
import { EXTRACTION_REVISION, type Repo } from "../store/codemap/types.ts";
import { capture, digest } from "./_files.ts";

export { changedFiles } from "./_files.ts";

export function sourceGeneration(scans: readonly { generation: string }[]) {
  return digest(JSON.stringify([EXTRACTION_REVISION, scans.map((scan) => scan.generation)]));
}

export function currentGeneration(map: string, repos: readonly Repo[], expected: string) {
  if (!expected || !repos.length) return false;
  const cited = citations(map);
  const inputs = repos.map((repo) => capture(repo, false, undefined, cited.get(repo.id)));
  return (
    sourceGeneration(inputs) === expected &&
    inputs.every((input) => !input.missing && !input.validate().length)
  );
}
