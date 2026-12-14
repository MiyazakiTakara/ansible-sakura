# Chart engine bundle

The prototype uses one chart engine, Apache ECharts 6.1.0, cut down to:

- series: bar, pie, scatter, heatmap and custom;
- components: grid, tooltip, legend, markLine, markArea, aria and title;
- renderer: SVG.

The bundle is 625 KB minified and 213 KB gzipped. It is committed in
`prototype/vendor/echarts/`, and the page never loads anything from a CDN.

## Dependencies and licences

Verified 2026-12-14 on a clean install from `package-lock.json`:

| Package | Version | Licence | In the served bundle |
|---|---|---|---|
| echarts | 6.1.0 | Apache-2.0 | yes |
| zrender | 6.1.0 | BSD-3-Clause | yes (ECharts rendering layer) |
| tslib | 2.3.0 | 0BSD | yes (TypeScript helpers) |
| esbuild | 0.25.12 | MIT | no, build only |

`prototype/vendor/echarts/` ships the ECharts `LICENSE` and `NOTICE`, plus
`LICENSE-zrender` and `LICENSE-tslib`. BSD-3-Clause requires its copyright
notice to travel with redistributed code. 0BSD does not, but the file is kept
for completeness. The build strips legal comments (`--legal-comments=none`),
so these files carry the notices.

## Known vulnerabilities

Checked with `npm audit` (0 findings) and the GitHub Advisory Database:

- **echarts:** GHSA-fgmj-fm8m-jvvx (XSS) affects versions below 6.1.0 and is
  fixed in 6.1.0, the version used here.
- **zrender:** GHSA-fhv8-fx5f-7fxf (prototype pollution) affects 5.0.0 to
  5.2.0 and 4.3.2 or older. 6.1.0 is not affected.
- **tslib:** no advisories.
- **esbuild:** GHSA-67mh-4wv8-2f99 affects 0.24.2 and older. GHSA-g7r4-m6w7-qqqr
  affects 0.27.3 up to 0.28.0, only through the development server on
  Windows. GHSA-gv7w-rqvm-qjhr is withdrawn. 0.25.12 is outside every
  affected range, and esbuild never reaches the browser.

## Rebuild

Rebuild after changing `entry.js` or a version:

```sh
cd design/sakura-reports/tools/echarts
npm ci --ignore-scripts
npm run build
sha256sum ../../prototype/vendor/echarts/echarts.sakura.min.js
```

The build is reproducible. A clean `npm ci` and `npm run build` give the
committed file byte for byte, with SHA-256
`f8e9aa3e05856444b2622e09404815d6f27a722697a6d809c076a43a752d230f`.

Before updating:

1. Pin exact versions in `package.json`.
2. Run `npm audit`, and check the GitHub advisories for echarts, zrender and
   tslib.
3. Refresh the licence files if a dependency changes.
