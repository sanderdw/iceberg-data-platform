import { copyFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";

// Serve Chart.js UMD from /assets/chart.umd.min.js so Open Generative UI sandboxes load it locally
// with zero external CDN requests under our strict CSP.
export function localChartJs() {
  const source = resolve(import.meta.dirname, "node_modules/chart.js/dist/chart.umd.min.js");
  let outDir = resolve(import.meta.dirname, "../ml/public");
  return {
    name: "local-chart-js",
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir);
    },
    configureServer(server) {
      server.middlewares.use("/assets/chart.umd.min.js", (_req, res, next) => {
        if (!existsSync(source)) return next();
        res.setHeader("Content-Type", "application/javascript; charset=utf-8");
        res.end(readFileSync(source));
      });
    },
    closeBundle() {
      if (!existsSync(source)) return;
      const target = resolve(outDir, "assets/chart.umd.min.js");
      mkdirSync(dirname(target), { recursive: true });
      copyFileSync(source, target);
    },
  };
}
