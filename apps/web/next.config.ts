import path from "node:path";
import type { NextConfig } from "next";

// OPERATORX_EXPORT=1 builds plain files for the API to serve. It sets the headers below itself.
const exported = process.env.OPERATORX_EXPORT === "1";

const config: NextConfig = {
  output: exported ? "export" : "standalone",
  outputFileTracingRoot: path.join(import.meta.dirname),
  turbopack: { root: path.join(import.meta.dirname) },
  poweredByHeader: false,
  headers: exported ? undefined : async () => [
    {
      source: "/:path*",
      headers: [
        // Another site must not be able to frame the dashboard and trick a click on "Approve".
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "no-referrer" },
      ],
    },
  ],
};

export default config;
