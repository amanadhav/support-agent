import path from "node:path";

import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // The app must build with frontend/ as the project root (Vercel) and never read files
  // above it, so pin the workspace root instead of letting it be inferred from lockfiles.
  turbopack: {
    root: path.resolve(__dirname),
  },
};

export default nextConfig;
