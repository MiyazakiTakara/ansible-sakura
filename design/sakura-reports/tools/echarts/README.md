# Chart engine bundle

The prototype uses one chart engine, Apache ECharts 6.1.0 (Apache-2.0),
reduced to bar, pie, scatter, heatmap and custom series (grid, tooltip, legend,
markLine, markArea, aria and title components) with the SVG
renderer: 625 KB minified, 213 KB gzip. The bundle is committed in `prototype/vendor/echarts/` together
with the ECharts `LICENSE` and `NOTICE`; the page never loads anything from
a CDN.

Rebuild after changing `entry.js` or the version:

```sh
cd design/sakura-reports/tools/echarts
npm install
npm run build
```

Pin `echarts` to an exact version and check `npm audit` before updating:
versions below 6.1.0 carry the XSS advisory GHSA-fgmj-fm8m-jvvx.
