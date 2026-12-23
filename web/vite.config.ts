import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";

function notices() {
  const modules = [
    "react",
    "react-dom",
    "scheduler",
    "lucide-react",
    "@tanstack/query-core",
    "@tanstack/react-query",
  ];
  return modules
    .map(
      (name) =>
        name + "\n" + readFileSync("node_modules/" + name + "/LICENSE", "utf8"),
    )
    .join("\n\n");
}

export default defineConfig({
  plugins: [
    react(),
    {
      name: "bundled-licenses",
      generateBundle() {
        this.emitFile({
          type: "asset",
          fileName: "third-party-licenses.txt",
          source: notices(),
        });
      },
    },
  ],
  server: {
    port: 5179,
    proxy: {
      "/api": "http://127.0.0.1:8785",
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
});
