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

export function matches(template: string, path: string) {
  const pattern = template.toLowerCase().split(" ", 1)[0] ?? "";
  const target = path.toLowerCase();
  if (pattern === target) return true;
  if (!target.startsWith("/") || !pattern.includes("{")) return false;
  const values = target.split("/");
  const parts = pattern.split("/");
  return (
    values.length === parts.length &&
    parts.every((part, i) => {
      const value = values[i];
      return (
        value === part ||
        (!!value &&
          (/^\{\w+\}$/.test(part) || (/^v\{\w+:apiversion\}$/.test(part) && /^v\d+(?:\.\d+)?$/.test(value))))
      );
    })
  );
}
