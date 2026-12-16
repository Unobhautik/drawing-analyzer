const api = process.env.API_URL || "http://localhost:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${api}/api/:path*` },
      { source: "/tiles/:path*", destination: `${api}/tiles/:path*` },
    ];
  },
};

export default nextConfig;
