export const THEME_STORAGE_KEY = "sonara.theme";
export const ACCENT_STORAGE_KEY = "sonara.accent";

/**
 * Runs synchronously in <head> before first paint so the cached theme and
 * accent (mirrored from the user's server-side preferences) apply without a
 * flash. Keep it dependency-free and wrapped in try/catch.
 */
export const THEME_SCRIPT = `(function(){try{
var d=document.documentElement,s=window.localStorage;
var t=s.getItem("${THEME_STORAGE_KEY}")||"dark";
var r=t==="system"?(window.matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"):(t==="light"?"light":"dark");
d.classList.toggle("dark",r==="dark");d.setAttribute("data-theme",r);d.style.colorScheme=r;
var a=s.getItem("${ACCENT_STORAGE_KEY}");
if(a&&/^#[0-9a-f]{6}$/i.test(a)){
var n=parseInt(a.slice(1),16),c=[(n>>16)&255,(n>>8)&255,n&255].map(function(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)});
var L=0.2126*c[0]+0.7152*c[1]+0.0722*c[2],dk=(L+0.05)/(0.0039+0.05),wh=1.05/(L+0.05);
d.style.setProperty("--brand",a);d.style.setProperty("--brand-foreground",dk>=wh?"#0b0d10":"#ffffff");
}}catch(e){}})();`;
