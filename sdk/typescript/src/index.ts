/**
 * Sonara SDK for TypeScript and JavaScript.
 *
 * - `SonaraClient`: the REST API with an API key (or a module's service key), with typed errors. Node and browsers.
 * - `events()`: server-sent events (`/api/v1/events`) as an async iterator, resuming with `since`.
 * - `ui`: the declarative interface blocks; `checkManifest` and the manifest types.
 * - `sonara-sdk/module`: everything a module service needs (Node): signatures, hooks, health, UI pages, actions,
 *   provider and recognition operations, and an HTTP server.
 * - `sonara-sdk/testing`: a mock Sonara server and a harness that calls a module as Sonara would (Node).
 * - `sonara-sdk/log`: JSON logging.
 */

export { SonaraAPIError, SonaraClient, apiRoot, query } from "./client.js";
export type { ClientOptions, Json, Page, Params, Track } from "./client.js";
export { EventParser, events } from "./events.js";
export type { EventOptions, SonaraEvent } from "./events.js";
export { CAPABILITIES, EVENTS, PERMISSIONS, checkManifest } from "./manifest.js";
export type { Capability, ConfigField, EventType, Frontend, Manifest, Permission } from "./manifest.js";
export * as ui from "./ui.js";

export const VERSION = "1.0.0";
export const API_VERSION = "1";
