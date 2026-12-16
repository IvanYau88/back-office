# Geist and Geist Mono

The Hub's own fonts, served by the board from this folder, so no page loads a font from the network.

- Source: the official `geist` npm package, version 1.10.0, by Vercel (https://www.npmjs.com/package/geist), from its `dist/fonts/geist-sans` and `dist/fonts/geist-mono` folders, unchanged.
- Tarball integrity: `sha512-se//HRh8eqvCv5jtWppNgmtAegg9tDHEfLJJcd7uJTDD0PLNwD3HcLQISGXzksmKGEEqSOK2mAxU3foHLI1fjQ==`.
- Files: `Geist-Regular.woff2` (400), `Geist-Medium.woff2` (500), `GeistMono-Regular.woff2` (400), `GeistMono-Medium.woff2` (500), the only weights `board.css` uses.
- License: SIL Open Font License 1.1, in `OFL.txt` beside them.

To add a weight, copy its file from the same release, add it to `server.py` `ASSETS` and to the `@font-face` rules in `board.css`.
