import { isPrivate } from "./sanitize.ts";

type Api = { method: string; path: string; status: number; requires: string };

export function publicApi({ path, status }: Api) {
  return (
    /^\/[a-z][a-z_-]{0,39}(?:\/(?:[a-z][a-z_-]{0,39}|:id)){0,5}$/i.test(path) &&
    path.split(":id").length <= 2 &&
    !isPrivate(path) &&
    !/\/(?:auth|sign[-_]?in|login|oauth|sso|logout|sign[-_]?out)\b/i.test(path) &&
    status >= 200 &&
    (status < 300 || (status >= 400 && status <= 599))
  );
}
export function supportedApi({ requires, status }: Api) {
  return requires === "status" && status >= 200 && status < 300;
}
export function apiExpectation({ method, path, status }: Api) {
  return `API ${method} ${path} ${status}`;
}
