# Local chart dependency

`lightweight-charts-5.2.1.mjs` is the unmodified standalone production ESM
distribution of TradingView Lightweight Charts 5.2.1 from the official npm
package. `provenance.json` records its tarball URL and verified SHA-512 package
integrity. The package's Apache-2.0 license is included alongside the module;
the application page retains the TradingView attribution link.

The standalone module includes its runtime chart dependencies and is served by
the local FastAPI static-file route. No CDN request is needed to render charts.
