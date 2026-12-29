import { declaredPageRoute } from "../endpoints.ts";

export const HUNT_PAGE_LIMIT = 15;

export function huntPage(page: string) {
  const [, qualifier = "", route] = /^([^:/]+:)?(\/(?!\/).*)$/s.exec(page) ?? [];
  return route ? qualifier + declaredPageRoute(route) : page;
}
