// Official loader 1.0.1 implements reset() but omits it from index.d.ts.
import '@amap/amap-jsapi-loader'
declare module '@amap/amap-jsapi-loader' {
  export function reset(): void
}
