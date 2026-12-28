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

export function urlPath(value: string) {
  return value.replace(/[?#].*$/s, "").replace(/^(?:[a-z][\w+.-]*:)?\/\/[^/]*/i, "");
}

export function normalizeRoute(value: string) {
  const hash = value.indexOf("#");
  const fragment = hash < 0 ? "" : value.slice(hash + 1);
  const path = urlPath(value);
  return pagePath(path, true) + (fragment ? `#${fragment}` : "");
}

export function recordId(route: string, path: string) {
  const pattern = route.split("/");
  const parts = path.split("/");
  const index = pattern.indexOf(":id");
  const id = parts[index];
  if (!id || pattern.lastIndexOf(":id") !== index || !exact(id, record)) return "";
  pattern[index] = id;
  return pattern.join("/") === path ? id : "";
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
