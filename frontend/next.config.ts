import type { NextConfig } from "next";

// STATIC_EXPORT=1 builds a static site (GitHub Pages); otherwise a standalone server.
const isStatic = process.env.STATIC_EXPORT === "1";
const basePath = process.env.NEXT_PUBLIC_BASE_PATH || "";

const nextConfig: NextConfig = isStatic
  ? { output: "export", basePath, images: { unoptimized: true }, trailingSlash: true }
  : { output: "standalone" };

export default nextConfig;
