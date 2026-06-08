/** Hash router with a navigation guard (used by the editor's dirty check).
 *
 * The guard runs before a route change takes effect; returning false reverts
 * the hash to the previous route without re-dispatching.
 */

const routes = [];
let currentRoute = null;
let suppressNext = false;
let navigationGuard = null; // async (nextRoute) => boolean

export function defineRoute(pattern, name) {
  const keys = [];
  const source =
    "^" +
    pattern.replace(/:[^/]+/g, (segment) => {
      keys.push(segment.slice(1));
      return "([^/]+)";
    }) +
    "$";
  routes.push({ regex: new RegExp(source), keys, name });
}

export function parseHash(hash) {
  const path = (hash || "#/").replace(/^#/, "") || "/";
  for (const route of routes) {
    const match = route.regex.exec(path);
    if (match) {
      const params = {};
      route.keys.forEach((key, i) => {
        params[key] = decodeURIComponent(match[i + 1]);
      });
      return { name: route.name, params, path };
    }
  }
  return { name: "not-found", params: {}, path };
}

export function setNavigationGuard(guardFn) {
  navigationGuard = guardFn;
}

export function navigate(path) {
  window.location.hash = "#" + path;
}

export function currentPath() {
  return currentRoute ? currentRoute.path : "/";
}

export function startRouter(onChange) {
  async function handleChange() {
    if (suppressNext) {
      suppressNext = false;
      return;
    }
    const next = parseHash(window.location.hash);
    if (navigationGuard && currentRoute && !(await navigationGuard(next))) {
      suppressNext = true;
      window.location.hash = "#" + currentRoute.path; // revert, no re-dispatch
      return;
    }
    currentRoute = next;
    onChange(next);
  }
  window.addEventListener("hashchange", handleChange);
  handleChange();
}
