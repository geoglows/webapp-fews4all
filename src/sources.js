// Central source hub for FEWS4All data files.
//
// Where the app's data lives, in one place, so there is a single spot to repoint
// it if the data ever moves.
//
// Everything comes from one release folder under OUTPUT_BASE and one archive
// folder under TILES_BASE. To serve from a different origin — an S3 bucket, a
// CDN — set the two environment variables below and every file follows, because
// they are all addressed relative to one or the other.
//
// Environment rather than an edit: the dev server wants the local paths and a
// deployment wants the bucket, and a constant that has to be changed by hand
// before a build is a constant someone ships wrong. Vite replaces
// `import.meta.env.VITE_*` at build time from .env, .env.production or the
// shell, so `VITE_DATA_BASE=https://…/fews4all/ npm run build` is the whole
// deployment story.
//
// The guard matters: `import.meta.env` exists under Vite and is undefined under
// plain node, and `node --test` imports this file through config.js. Reaching
// into undefined would take the test suite down with it.
const ENV = (typeof import.meta !== "undefined" && import.meta.env) || {};

/** A base that always ends in exactly one slash, so callers can concatenate. */
const asBase = (value, fallback) => {
  const v = String(value || fallback);
  return v.endsWith("/") ? v : v + "/";
};

// One forecast release's delivered tables. The default is the dev-server path —
// Vite serves the project root, so fews4all_data resolves while `npm run dev`
// is running.
export const OUTPUT_BASE = asBase(ENV.VITE_DATA_BASE, "/fews4all_data/");

// The vector tile archives: the hexagon geometry and the stream network. They
// are NOT under OUTPUT_BASE — they belong to no release, change only when the
// cell universe or the river network changes, and are several gigabytes, so
// they sit in their own place and are addressed separately.
export const TILES_BASE = asBase(ENV.VITE_TILES_BASE, "/backend/static/tiles/");

/* The archive a release's layer row is asking for, resolved HERE rather than
 * trusted as written.
 *
 * step5 stamps the archive's location into every release.json at publish time,
 * so all 42 releases on disk carry `pmtiles:///backend/static/tiles/cells.pmtiles`
 * — the path the dev server uses. Serving from a bucket would strand every one
 * of them: step back past the changeover and the app would ask for a path that
 * does not exist in production, and the map would go blank with no clue why.
 *
 * So the release's URL is read as a NAME, not an address. Whatever archive it
 * names it still gets; where that archive lives is a property of the deployment
 * and is decided at run time. An archive is immutable and a release is
 * immutable; where they are served from is neither, and the data should not be
 * carrying that opinion around.
 *
 * Anything that is not a `pmtiles://` url is left exactly as it came.
 */
export const archiveUrl = (url) => {
  const raw = String(url || "");
  if (!raw.startsWith("pmtiles://")) return raw;
  const name = raw.split("/").pop();
  return name ? `pmtiles://${TILES_BASE}${name}` : raw;
};

// Which release to draw is NOT hardcoded any more. Step 2 writes the folder name
// into current_release.txt when a run finishes, so the app follows the pipeline
// instead of needing an edit and a redeploy every morning. Two properties of that
// file matter: it is written last, so it never points at a half-built release,
// and it names the release step 2 actually published rather than whichever folder
// happens to sort last — a rerun of an older date would otherwise drag the app
// onto a newer, unrelated one.
//
// FALLBACK_RELEASE is what the app draws when the pointer cannot be read at all,
// which in practice means a static deployment that ships one release and no
// pointer. It is the last resort, not the normal path.
export const FALLBACK_RELEASE = "2026-09-23";

// Every release the pipeline has published, summarised. Needed because a browser
// cannot list a directory, so without this the app can only ever know about the
// one release the pointer names.
export const RELEASE_INDEX_URL = OUTPUT_BASE + "releases.json";

/* `2026-11-05` -> `<base>2026/11/05/processed/`.
 *
 * The date is the path. The tree is laid out to be copied to a bucket as-is, and
 * a bucket is a flat namespace pretending to be a tree — YYYY/MM/DD sorts and
 * lists cleanly where a thousand sibling folders do not. Changing OUTPUT_BASE to
 * that bucket's URL is still the only edit needed to serve from it. */
export const releaseBase = (name) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(name || ""));
  return m ? `${OUTPUT_BASE}${m[1]}/${m[2]}/${m[3]}/processed/`
           : OUTPUT_BASE + name + "/";
};

export async function loadReleaseIndex() {
  try {
    const r = await fetch(RELEASE_INDEX_URL, {cache: "no-store"});
    if (!r.ok) return null;
    const data = await r.json();
    return Array.isArray(data.releases) && data.releases.length ? data : null;
  } catch {
    // An older deployment has no index. The app still draws today; it just
    // cannot offer history, which is a missing feature rather than a failure.
    return null;
  }
}

export async function resolveRelease() {
  let release = FALLBACK_RELEASE;
  try {
    const r = await fetch(OUTPUT_BASE + "current_release.txt", {cache: "no-store"});
    if (r.ok) {
      const name = (await r.text()).trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(name)) release = name;
    }
  } catch {
    // No pointer served, or offline. The fallback is a usable answer; a failed
    // fetch here must not be the reason the map stays blank.
  }
  return {release, base: releaseBase(release)};
}

// Nothing is fetched from public/ any more. The flash polygons used to be a
// static data_flash_floods.geojson shipped with the site, which is exactly how
// they came to be frozen on 23 September while the pipeline published fresh ones
// into every release and nothing read them. They now come from the release like
// everything else: RELEASE_BASE + "flash_areas.geojson".
//
// The cells, the basins, the stream network and the ADM boundaries all used to be
// whole-world GeoJSON downloads too; they are vector tile archives now, or
// retired outright, and their files are in Other/retired/.
