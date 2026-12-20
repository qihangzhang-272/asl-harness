import { defineConfig } from "vite";
import path from "node:path";
import { fileURLToPath } from "node:url";

const desktopNodeModules = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "node_modules");

export default defineConfig({
  base: "./",
  resolve: {
    alias: {
      mermaid: path.join(desktopNodeModules, "mermaid"),
      marked: path.join(desktopNodeModules, "marked"),
      dompurify: path.join(desktopNodeModules, "dompurify"),
      "lucide-react": path.join(desktopNodeModules, "lucide-react"),
      react: path.join(desktopNodeModules, "react"),
      "react-dom": path.join(desktopNodeModules, "react-dom"),
    },
  },
  build: { outDir: "dist", emptyOutDir: true, rolldownOptions:{input:{app:'index.html',check:'mermaid-check.html'}} },
});
