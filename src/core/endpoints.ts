import { isPrivate } from "./sanitize.ts";

const named = new URLPattern({ pathname: String.raw`/:name(:[a-zA-Z_]\w*)` });
const record = new URLPattern({
  pathname: String.raw`/:record(\d+|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})`,
});

function exact(part: string, pattern: URLPattern) {
  const pathname = `/${part}`;
  return pattern.exec({ pathname })?.pathname.input === pathname;
}

function pagePath(path: string, concrete: boolean) {
  const parts = path
    .split("/")
    .filter(Boolean)
    .map((part) => (exact(part, named) || (concrete && exact(part, record)) ? ":id" : part));
  return `/${parts.join("/")}`;
}

export function declaredPageRoute(route: string) {
  return pagePath(route, false);
}

export function pageRoute(page: string) {
  const colon = page.startsWith("/") ? -1 : page.indexOf(":");
  return page && declaredPageRoute(page.slice(colon + 1) || page);
}

export type RouteMapping = {
  origin?: string;
  paths: readonly string[];
  routes?: Readonly<Record<string, string>>;
};
function routeMatch(route: string, base: string) {
  return route === base || (base !== "/" && route.startsWith(`${base}/`));
}
export function canonicalPageRoute(page: string, mappings: readonly RouteMapping[] = [], origin?: string) {
  const normalized = pageRoute(page);
  const frameRoutes = origin ? mappings.filter((m) => m.origin === origin) : mappings;
  const owners = new Set(
    frameRoutes.filter((m) => m.paths.some((p) => routeMatch(normalized, pageRoute(p)))).map((m) => m.origin),
  );
  if (owners.size > 1) return { route: normalized, mapped: false, unmappedModule: true };
  if (!normalized) return { route: "", mapped: false, unmappedModule: false };
  for (const fr of frameRoutes) {
    for (const [shell, mod] of Object.entries(fr.routes ?? {})) {
      const shellNorm = pageRoute(shell),
        modNorm = pageRoute(mod);
      if (modNorm && routeMatch(normalized, modNorm))
        return { route: shellNorm + normalized.slice(modNorm.length), mapped: true, unmappedModule: false };
      if (shellNorm && routeMatch(normalized, shellNorm))
        return { route: normalized, mapped: false, unmappedModule: false };
    }
  }
  const unmappedModule = frameRoutes.some((fr) => fr.paths.some((p) => routeMatch(normalized, pageRoute(p))));
  return { route: normalized, mapped: false, unmappedModule };
}
export function moduleRoutesForShell(shellPage: string, frameRoutes: readonly RouteMapping[] = []) {
  const normalized = pageRoute(shellPage);
  const found: string[] = [];
  for (const fr of frameRoutes) {
    for (const [shell, mod] of Object.entries(fr.routes ?? {})) {
      const shellNorm = pageRoute(shell),
        modNorm = pageRoute(mod);
      if (shellNorm && modNorm && routeMatch(normalized, shellNorm))
        found.push(modNorm + normalized.slice(shellNorm.length));
    }
  }
  return [...new Set(found)];
}
export function matchesCasePage(
  casePage: string,
  actualRoute: string,
  allowChild: boolean,
  frameRoutes: readonly RouteMapping[] = [],
  origin?: string,
) {
  const listed = canonicalPageRoute(casePage, frameRoutes, origin).route;
  const actual = canonicalPageRoute(actualRoute, frameRoutes, origin).route;
  if (!listed || !actual) return false;
  return (
    matchesRoute(listed, actual) ||
    (allowChild &&
      listed !== "/" &&
      matchesRoute(listed, actual.split("/").slice(0, listed.split("/").length).join("/")))
  );
}

export function matchesRoute(route: string, path: string) {
  const pattern = route.split("/");
  const parts = path.split("/");
  return (
    pattern.length === parts.length &&
    pattern.every((part, i) => part === parts[i] || (part.startsWith(":") && !!parts[i]))
  );
}

export function urlPath(value: string) {
  return value.replace(/[?#].*$/s, "").replace(/^(?:[a-z][\w+.-]*:)?\/\/[^/]*/i, "");
}

export function normalizeRoute(value: string) {
  const hash = value.indexOf("#");
  const fragment = hash < 0 ? "" : value.slice(hash + 1);
  const path = urlPath(value);
  return pagePath(path, true) + (fragment ? `#${fragment}` : "");
}

export function bindApiPath(route: string, path: string, endpoint: string) {
  if (!matchesRoute(route, path)) return;
  if (!endpoint.includes("/:")) return endpoint;
  const parts = path.split("/");
  const values = route.split("/").flatMap((part, i) => (part.startsWith(":") ? [parts[i]] : []));
  if (values.some((id) => !id || !/^[a-z0-9][a-z0-9_.-]*$/i.test(id))) return;
  const parameters = /\/:\w+/g;
  if (endpoint.match(parameters)?.length !== values.length) return;
  return endpoint.replace(parameters, () => `/${values.shift()}`);
}

const parameter = /\{\*{0,2}[^{}/]*\}|\$\{[^{}]*\}/g;
function template(path: string) {
  return path.replace(parameter, "{param}").replace(/\/:\w+\??(?=\/|$)/g, "/{param}");
}

export function restContract(verb: string, path: string) {
  if (!/^[A-Z]+$/.test(verb) || !path.startsWith("/")) return [];
  const clean = path.length > 1 ? path.replace(/\/+$/, "") : path;
  const optional = /^(.*)\/\{\w+(?::[^{}/]*)?(?:\?|=[^{}]*)\}$/.exec(clean)?.[1];
  const all = optional === undefined ? [clean] : [clean, optional || "/"];
  return all.map((item) => `rest:${verb} ${template(item).toLowerCase()}`);
}
export function fieldContract(category: string, field: string) {
  if (!/^(?:query|mutation|subscription)$/.test(category) || !/^[A-Za-z_]\w*$/.test(field)) return "";
  const name = field.charAt(0).toLowerCase() + field.slice(1);
  return `gql:${category.charAt(0).toUpperCase()}${category.slice(1)}.${name}`;
}
export function contractPath(name: string) {
  return /^rest:[A-Z]+ (\/.*)$/.exec(name)?.[1] ?? "";
}

export function matches(declared: string, path: string) {
  const pattern = template((contractPath(declared) || declared).split(" ", 1)[0] ?? "").toLowerCase();
  const target = path.toLowerCase();
  if (pattern === target || pattern === template(target)) return true;
  if (!target.startsWith("/") || !pattern.includes("{param}")) return false;
  const values = target.split("/");
  const parts = pattern.split("/");
  return (
    values.length === parts.length &&
    parts.every((part, i) => {
      const value = values[i];
      return (
        value === part ||
        (!!value && (part === "{param}" || (part === "v{param}" && /^v\d+(?:\.\d+)?$/.test(value))))
      );
    })
  );
}

const place = new RegExp(
  [
    String.raw`(?<=^|\/)(?::[a-z_][\w-]*|\{[^/{}]*\}|\[{1,2}(?:\.{3})?[a-z_]\w*\]{1,2})(?=$|[/?#])`,
    String.raw`(?<=[?&][^=&#]*=)(?::[a-z_]\w*|\{[a-z_]\w*\})(?=$|[&#])`,
  ].join("|"),
  "gi",
);
function local(address: string) {
  return address.replace(/^[a-z]+:\/\/[^/]+/i, "").replace(/%(?:3a|5b|5d|7b|7d)/gi, decodeURIComponent);
}
export function unfilled(address: string) {
  return local(address).search(place) >= 0;
}
function encoded(address: string) {
  const { pathname, search, hash } = new URL(address, "http://app.invalid");
  return (pathname + search + hash).replace(/%[0-9a-f]{2}/gi, (code) => code.toUpperCase());
}
export function sameAddress(saved: string, address: string) {
  const blank = "blank-to-fill";
  const parts = encoded(unfilled(saved) ? local(saved).replace(place, blank) : saved)
    .split(blank)
    .map((part) => part.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&"));
  return new RegExp(`^${parts.join("[^/?#&]+")}$`).test(encoded(address));
}

type Api = { method: string; path: string; status: number; requires: string };

function publicPath(path: string) {
  const url = URL.parse(path, "https://app.invalid");
  return (
    !!url &&
    (path === url.pathname || path === url.origin + url.pathname) &&
    /^https?:$/.test(url.protocol) &&
    /^\/[a-z][a-z0-9_.-]*(?:\/(?:[a-z0-9][a-z0-9_.-]*|:[a-z_]\w*))*$/i.test(url.pathname) &&
    !/\/(?:sign[-_]?in|login|oauth|sso|logout|sign[-_]?out)\b/i.test(url.pathname) &&
    !isPrivate(path)
  );
}
export function passiveApiPath(path: string) {
  return publicPath(path) && !/graphql/i.test(path);
}
export function publicApi({ path, status }: Api) {
  return publicPath(path) && status >= 200 && (status < 300 || (status >= 400 && status <= 599));
}
export function supportedApi(api: Api) {
  return api.requires === "status" && publicApi(api) && passiveApiPath(api.path);
}
export function apiExpectation({ method, path, status }: Api) {
  return `API ${method} ${path} ${status}`;
}
