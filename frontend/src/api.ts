import type { FeatureCollection, Geometry } from 'geojson';

export interface City {
  name: string;
  population: number;
  building_count: number;
  blocks_count: number;
  bounds: [number, number, number, number];
  data_version: string;
}

export type LayerName = 'buildings' | 'blocks' | 'services';
export interface IndicatorMap {
  available: boolean;
  layer: LayerName;
  overview_layer?: LayerName;
  missing?: boolean;
  capped?: boolean;
  overlays?: LayerName[];
  field: string;
  range: [number, number];
  colors: string[];
}

export interface ServiceProvision {
  hidden?: boolean;
  service: string;
  name: string;
  value: number | null;
  minutes: number | null;
  demand: number | null;
  within: number | null;
  weight?: number | null;
  estimated_count: number | null;
  count: number | null;
  excluded_count: number;
  exclusion_reason?: string | null;
  reason: string | null;
}

export interface Indicator {
  details?: {basis?: string; method?: string; components?: ServiceProvision[];
    period?: string; origin?: string; links?: string[]};
  id: string;
  number: string;
  groups: { number: string; name: string }[];
  name: string;
  value: number | null;
  unit: string;
  precision: number;
  scale: number;
  status: 'ready' | 'partial' | 'missing' | 'unavailable' | 'not_applicable' | 'missing_input' | 'missing_method' | 'failed';
  is_synthetic?: boolean;
  is_test_method?: boolean;
  is_estimated?: boolean;
  source?: string;
  criterion_id?: string;
  dependencies?: {id: string; weight?: number}[];
  operation?: 'service' | 'unavailable' | 'weighted_mean' | 'k_sd';
  direction?: 'higher_is_better' | 'lower_is_better';
  coverage?: number;
  population_coverage?: number;
  reason?: string | null;
  todo?: string | null;
  service?: string;
  map: IndicatorMap | null;
  run_id: string | null;
}
export interface CityIndicators {
  items: Indicator[];
  derived?: Indicator[];
  services?: ServiceProvision[];
}

export type LayerData = FeatureCollection<Geometry, Record<string, unknown>> & {
  metadata?: { truncated?: boolean };
};

export type ScenarioState = 'baseline' | 'scenario' | 'delta';
export const scenarioStates: {value: ScenarioState; label: string}[] = [
  {value: 'baseline', label: 'Исходное'},
  {value: 'scenario', label: 'Проект'},
  {value: 'delta', label: 'Изменение'},
];

export interface ScenarioBaseline {
  id: string;
  name: string;
  is_synthetic: boolean;
  bounds: City['bounds'];
  example_block_ids?: string[];
}

export interface ScenarioAssignment {
  id: string;
  version: string;
  baseline_id: string;
  baseline_version: string;
  is_synthetic: boolean;
  blocks: LayerData;
  generation?: {zones: LayerData};
  contour: Geometry;
}

export type ComparedValue = number | string | boolean | null;

interface ScenarioComparison {
  id: string;
  name: string;
  unit?: string;
  baseline?: ComparedValue;
  scenario?: ComparedValue;
  delta?: ComparedValue;
  reason?: string | null;
  layer_id?: string | null;
}

export interface ScenarioIndicator extends ScenarioComparison {
  source?: Partial<Record<'baseline' | 'scenario', Indicator['details']>>;
  estimated?: Partial<Record<ScenarioState, boolean>>;
  number?: string;
  groups?: Indicator['groups'];
  precision?: number;
}

export interface TravelStats {
  reachable_share?: number | null;
  within_share?: number | null;
  minutes?: number | null;
  reason?: string | null;
}

export interface RiskComponent extends ScenarioComparison {
  coverage?: {comparable:number; total:number};
  achieved?: boolean;
  service?: string;
  indicator?: string;
  criterion_path?: string[];
  damage_parts?: Record<string, number>;
  available_m2?: number;
  changed_m2?: number;
  deficit?: Record<string, number | null>;
  settlement?: Record<string, string | null>;
  change_pct?: number | null;
  value?: number | null;
  baseline_value?: number | null;
  scenario_value?: number | null;
  contribution?: number | null;
  indicator_numbers?: string[];
  violation_change?: 'persistent' | 'new' | 'resolved' | null;
  raw_value?: number | null;
  baseline_raw_value?: number | null;
  weight?: number | null;
  source?: unknown;
  operation?: string;
  status?: string;
  components?: RiskComponent[];
  normalization?: Record<string, unknown>;
  input_sources?: Record<string, unknown>;
  version?: string;
  aggregation?: string;
  baseline_check?: string;
  scenario_check?: string;
  counts?: Record<string, unknown>;
  comparison?: {
    population_baseline?: TravelStats;
    population_scenario?: TravelStats;
  };
  cash_flows?: Record<string, unknown> | null;
  is_synthetic?: boolean;
}

export interface RiskGroup extends RiskComponent {
  value: number | null;
  status: string;
  components: RiskComponent[];
  admissibility?: string;
  admissibility_label?: string;
  observed_loss?: {maximum:number; groups:number};
  parks?: {share:number; new_m2:number; project_m2:number; contour_m2:number; project_share?:number; project_area_m2?:number} | null;
  walk_access?: {baseline:number; scenario:number; loss:number; types:string[]; residents:number; source:string};
}

export interface ScenarioLayer {
  id: string;
  name: string;
  unit: string;
  range: [number, number];
  delta_range?: [number, number];
  colors?: string[];
  precision?: number;
}

export interface ManagementEfficiency {
  name: string;
  score: number | null;
  value: number | null;
  reason?: string;
  forced: boolean;
  components: RiskComponent[];
  checks: {id:string; actual:number|null; limit:number|null; unit?:string; sign:string; status:string}[];
  changes: {components?: RiskComponent[]};
  calendar: {deadlines?: {id:string; name:string; deadline:number; first_reached:number|null; achieved:boolean|null}[];
    periods?: {period:number; events:string[]; objects?:string[]; effect:number; cumulative:number}[]; first_reached?: Record<string,number>};
  finance: {values:Record<string,number|null>; reasons:Record<string,string>; currency?:string; metric?:string; source?:string; price_basis?:string; rate?:number; discounted?:number[]; flows?:number[]};
  target_objects: {id:string; present:boolean; differences:string[]}[];
}

export interface ScenarioResult {
  building_layers?: {bounds: City['bounds']; baseline: LayerData; scenario: LayerData; services?: LayerData};
  block_layers: Record<string, Record<string, Record<ScenarioState, number|null> & {
    estimated?: Partial<Record<ScenarioState, boolean>>;
  }>>;
  passport: {block_ids:string[]; blocks:LayerData};
  service_norms?: Record<string, {threshold_minutes:number; demand_per_1000:number; source:string}>;
  service_totals?: Record<'baseline'|'scenario',Record<string, {demand:number; supplied:number}>>;
  management_efficiency?: ManagementEfficiency;
  id: string;
  name: string;
  is_synthetic: boolean;
  city: City;
  criteria: RiskGroup[];
  layers: ScenarioLayer[];
  indicators: ScenarioIndicator[];
}

export type ScenarioMap = {
  kind: 'assignment';
  baselineId: string;
  selected: string[];
  onToggle: (id: string) => void;
} | {
  kind: 'result';
  buildings?: ScenarioResult['building_layers'];
  blocks: LayerData;
  values?: ScenarioResult['block_layers'][string];
  state: ScenarioState;
};

export const scenarioDownload = (id: string) => `/api/scenarios/${encodeURIComponent(id)}?download=true`;

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api${path}`, init);
  if (!response.ok) {
    let detail = `Ошибка запроса (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: unknown; message?: unknown };
      const value = body.detail ?? body.message;
      if (typeof value === 'string') detail = value;
      else if (Array.isArray(value)) {
        const messages = value.flatMap(item => typeof item?.msg === 'string' ? [item.msg] : []);
        if (messages.length) detail = messages.join('. ');
      }
    } catch {
      // Preserve a useful status when the upstream is unavailable or returns HTML.
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  city: (signal?: AbortSignal) => request<City>('/city', {signal}),
  indicators: (signal?: AbortSignal) => request<CityIndicators>('/indicators', {signal}),
  indicatorLayer: (id: string, layer: LayerName, params: URLSearchParams, signal: AbortSignal) =>
    request<LayerData>(`/indicators/${encodeURIComponent(id)}/layers/${layer}?${params}`, {signal}),
  layer: (layer: LayerName, params: URLSearchParams, signal: AbortSignal) =>
    request<LayerData>(`/layers/${layer}?${params}`, {signal}),
  scenarioBaselines: (signal: AbortSignal) => request<{items: ScenarioBaseline[]}>('/scenario-baselines', {signal}),
  scenarioBlocks: (baseline: string, params: URLSearchParams, signal: AbortSignal) =>
    request<LayerData>(`/scenario-baselines/${encodeURIComponent(baseline)}/blocks?${params}`, {signal}),
  createAssignment: (baseline: string, blockIds: string[], testProfile?:string) =>
    request<ScenarioAssignment>('/scenario-assignments', {method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({baseline_id: baseline, block_ids: blockIds, generation: true, test_profile:testProfile})}),
  createScenario: (assignment: ScenarioAssignment, name: string, buildings: File) => {
    const body = new FormData();
    body.append('assignment_id', assignment.id);
    body.append('assignment_version', assignment.version);
    body.append('name', name);
    body.append('buildings', buildings);
    return request<ScenarioResult>('/scenarios', {method: 'POST', body});
  },
};

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Не удалось выполнить запрос';
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}
