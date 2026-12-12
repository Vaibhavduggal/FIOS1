import { dirname } from "path";
import { fileURLToPath } from "url";
import { FlatCompat } from "@eslint/eslintrc";

const compat = new FlatCompat({ baseDirectory: dirname(fileURLToPath(import.meta.url)) });

export default [
  { ignores: [".next/**", "node_modules/**", "public/**", "next-env.d.ts"] },
  ...compat.extends("next/core-web-vitals", "next/typescript"),
  {
    // the API's JSON is loosely typed on purpose; apostrophes in copy are fine. Hook rules stay errors.
    rules: { "@typescript-eslint/no-explicit-any": "off", "react/no-unescaped-entities": "off" },
  },
];
