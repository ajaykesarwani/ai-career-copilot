// Bundles the popup into a single classic script. esbuild (not tsc) so imports resolve
// and the output is one file the MV3 CSP (`script-src 'self'`) will load.
import { build, context } from 'esbuild'

const options = {
  entryPoints: { popup: 'src/popup.ts' },
  outdir: 'dist',
  bundle: true,
  format: 'iife',
  target: 'chrome120',
  sourcemap: true,
  logLevel: 'info',
}

if (process.argv.includes('--watch')) {
  const ctx = await context(options)
  await ctx.watch()
} else {
  await build(options)
}
