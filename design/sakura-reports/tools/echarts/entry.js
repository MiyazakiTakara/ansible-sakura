/* Sakura Reports chart engine: Apache ECharts 6.1.0, reduced to the chart
 * types and components the design system uses, SVG renderer only.
 * Rebuild: see tools/echarts/README.md. Output is vendored in
 * prototype/vendor/echarts/ so nothing is loaded from a CDN. LineChart is left
 * out until reports carry history (DESIGN.md, future charts). */
import * as echarts from "echarts/core";
import { BarChart, PieChart, ScatterChart, HeatmapChart, CustomChart } from "echarts/charts";
import { GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, MarkAreaComponent,
  AriaComponent, TitleComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";

echarts.use([BarChart, PieChart, ScatterChart, HeatmapChart, CustomChart,
  GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, MarkAreaComponent,
  AriaComponent, TitleComponent, SVGRenderer]);

window.echarts = echarts;
