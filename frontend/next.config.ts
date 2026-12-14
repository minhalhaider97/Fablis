import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  // CPU visual verification can run for the configured 360-second model deadline.
  experimental: { proxyTimeout: 420_000 },
  async rewrites() {
    const backendUrl = process.env.BACKEND_URL;

    if (!backendUrl) {
      return [];
    }

    return [
      {
        source: "/api/v1/:path*",
        destination: backendUrl.replace(/\/$/, "") + "/api/v1/:path*",
      },
    ];
  },
};

export default nextConfig;

