import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  logging: {
    incomingRequests: {
      ignore: [/^\/github\/callback(?:\?|$)/],
    },
  },
};

export default nextConfig;
