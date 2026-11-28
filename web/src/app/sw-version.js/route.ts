/**
 * Imported by the service worker. It changes with every build, which makes browsers install the new
 * worker; the page then offers to reload.
 */
export const dynamic = "force-static";

export function GET() {
  const version = JSON.stringify(process.env.NEXT_PUBLIC_SONARA_BUILD || "dev");
  return new Response(`self.SONARA_SW_VERSION = ${version};\n`, {
    headers: { "Content-Type": "application/javascript; charset=utf-8", "Cache-Control": "no-cache" },
  });
}
