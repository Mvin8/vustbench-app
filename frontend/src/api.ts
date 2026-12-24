import type { FeatureCollection, Geometry } from 'geojson';

export interface EnvironmentDetail {
  buildings: LayerData;
  coordinates: [[number,number],[number,number],[number,number],[number,number]];
  size: number;
  pixels: string;
  low: number;
  date: string;
  times: string[];
  frames: string[];
}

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
  provision_levels?: boolean;
  missing?: boolean;
  capped?: boolean;
  overlays?: LayerName[];
  field: string;
  range: [number, number];
  colors: string[];
  stops?: number[];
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
  visible?: boolean;
  is_pilot?: boolean;
  layer_id?: string | null;
  details?: {is_estimated?:boolean; source?: string; basis?: string; method?: string; components?: ServiceProvision[];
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
  dependencies?: unknown[];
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
export interface CatalogRole {
  id: string;
  visible?: boolean;
  groups?: Indicator['groups'];
  number:string;
  name:string;
  unit:string;
  comparison_only?:boolean;
  dependencies:unknown[];
}
export interface SettlementProfile {
  axes: (number | null)[];
  type_id: string | null;
  type_name: string | null;
  reason: string | null;
}
export interface SettlementGroup {
  id: string;
  name: string;
  baseline: SettlementProfile;
  scenario?: SettlementProfile;
  delta?: (number | null)[];
  reason?: string | null;
}
export interface CityIndicators {
  profile_services?:string[];
  typology?: SettlementGroup[];
  assessment?: CatalogRole[];
  assessment_groups?: Record<string, string[]>;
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
  definition?: {result_field?:string; calculator?:string};
  visible?: boolean;
  is_pilot?: boolean;
  dependencies?: unknown[];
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
  method?: string;
  coverage?: {comparable:number; total:number};
  comparable?: {baseline:number|null; scenario:number|null; delta:number|null};
  achieved?: boolean;
  service?: string;
  indicator?: string;
  criterion_path?: string[];
  damage_parts?: Record<string, number>;
  available_m2?: number;
  changed_m2?: number;
  settlement?: Record<string, string | null>;
  change_pct?: number | null;
  value?: number | null;
  baseline_value?: number | null;
  scenario_value?: number | null;
  contribution?: number | null;
  indicator_numbers?: string[];
  indicator_ids?: string[];
  loss?: number | null;
  delay?: number | null;
  is_estimated?: boolean;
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

interface SupportSnapshot {
  mean:number|null;
  gap:number|null;
  count:number;
  min_groups:string[];
  max_groups:string[];
  reason:string|null;
}

export interface SupportSummary {
  baseline:SupportSnapshot;
  scenario:SupportSnapshot;
  selected_count:number;
  mean_delta:number|null;
  gap_delta:number|null;
  loss:number|null;
  loss_groups:string[];
  reason:string|null;
}

export interface RiskGroup extends RiskComponent {
  area_weights?: Record<string,number>;
  support_summary?: SupportSummary;
  dimensions?: RiskComponent[];
  damage_estimate?: {method:string; radius_m:number; source:string};
  indicator_links?: {indicator:string; path:string[]}[];
  outside_eligible_m2?: number | null;
  value: number | null;
  status: string;
  components: RiskComponent[];
  admissibility?: string;
  admissibility_label?: string;
  methodology_version?:string;
  areas?: Record<string, {value:number|null; groups:RiskComponent[]; support_summary?:SupportSummary; service_totals?: ScenarioResult['service_totals'];
    provision?:Record<string, {baseline:number|null;scenario:number|null;delta:number|null}>}>;
  available_ratio?: {baseline:number|null; scenario:number|null};
  occupation?: {new_m2?:number; free_before_m2?:number|null; released_m2?:number; nature_share?:number|null; is_estimated?:boolean};
  observed_loss?: {maximum:number; groups:number};
  parks?: {share:number; new_m2:number; project_m2:number; contour_m2:number; project_share?:number; project_area_m2?:number} | null;
  walk_access?: {baseline:number; scenario:number; loss:number; types:string[]; residents:number; source:string};
}

export type ServiceState = Exclude<ScenarioState,'delta'>;

export interface ScenarioLayer {
  providers?:Partial<Record<ServiceState,LayerData>>;
  building_services?: Partial<Record<'baseline'|'scenario', string[]>>;
  building_delta?: boolean;
  bounds?: City['bounds'];
  id: string;
  name: string;
  unit: string;
  range: [number, number];
  delta_range?: [number, number];
  colors?: string[];
  precision?: number;
}

export const projectVersion = 'project-2';

export interface ManagementEfficiency {
  version: typeof projectVersion;
  calibrated: boolean;
  checks: {id:string; actual:number|null; limit:number|null; unit?:string; sign:string; status:string}[];
  forced: boolean;
  diagnostics?: RiskGroup[];
  is_estimated?: boolean;
  name: string;
  score: number | null;
  value: number | null;
  reason?: string | null;
  components: RiskComponent[];
  admissibility?: string;
  admissibility_label?: string;
}

export type ProfilePair = Record<ScenarioState, number|null>;
export interface ProfileNode extends ProfilePair {
  id:string;
  name:string;
  reason?:string;
  baseline_weight?:number;
  scenario_weight?:number;
  children?:ProfileNode[];
}
export type ProfileInput = ScenarioIndicator & ProfilePair & {
  service?:string|null;
  local?:Record<'baseline'|'scenario',{facilities:number;capacity:number;demand:number;supplied:number}>;
};
export interface BlockDetail {
  support:ProfilePair;
  reason?:string;
  run_id:string;
  block_id:string;
  bounds:City['bounds'];
  risk:number|null;
  efficiency:number|null;
  known:number;
  groups:(ProfileNode & {risk:number|null;children:ProfileNode[]})[];
  axes:ProfilePair[];
  indicators:ProfileInput[];
}

type Distribution=Record<'gain'|'loss'|'stable'|'unknown',{blocks:number}>;

export interface AssessmentScope {
  bounds:City['bounds'];
  row:{efficiency:number|null; [key:string]:number|boolean|null|undefined};
  ids?:string[];
  count:number;
  distribution:Distribution;
  group_distributions?:Record<string,Distribution>;
  loss_any_group?:number;
}

interface CalculationStage {stage:string; criterion?:string|null}
export interface ScenarioProgress extends CalculationStage {
  percent:number;
  current?:CalculationStage;
}

export interface ScenarioResult {
  environment?:{bounds:City['bounds'];zone_ids:string[]};
  capitalization?:{bounds?:City['bounds']};
  scopes?:Record<string,AssessmentScope>;
  block_ids?:string[];
  admission?:{admissibility:string;admissibility_label:string};
  typology?: SettlementGroup[];
  lineage?: {indicators:Record<string,CatalogRole>};
  blocks?: LayerData;
  land_blocks?: LayerData;
  damage_blocks?: LayerData;
  building_states?: ServiceState[];
  building_layers?: {bounds: City['bounds']; baseline: LayerData; scenario: LayerData; services?: LayerData};
  block_layers: Record<string, Record<string, Record<ScenarioState, number|null> & {
    estimated?: Partial<Record<ScenarioState, boolean>>;
  }>>;
  passport: {block_ids:string[]; blocks:LayerData; environment_source?:{id:string}; building_evaluation?:{spatial_version?:string}};
  service_norms?: Record<string, {threshold_minutes:number; demand_per_1000:number|null; source:string}>;
  service_totals?: Record<'baseline'|'scenario',Record<string, {demand:number; supplied:number}>>;
  management_efficiency?: ManagementEfficiency | null;
  id: string;
  name: string;
  is_synthetic: boolean;
  city: City;
  criteria: RiskGroup[];
  layers: ScenarioLayer[];
  indicators: ScenarioIndicator[];
}

export type ScenarioMap = {
  kind: 'baseline';
  baselineId: string;
} | {
  kind: 'result';
  resultId: string;
  blockId?:string;
  projectBounds?:City['bounds'];
  cityBounds?:City['bounds'];
  service?:{
    providers?:ScenarioLayer['providers'];
    input?:ProfileInput;
    state:ServiceState;
    onState:(state:ServiceState)=>void;
    onClose:()=>void;
  };
  nearbyBuildings?: boolean;
  environmentDetail?: boolean;
  riskLayer?:boolean;
  effectLayer?:boolean;
  changeLayer?:boolean;
  axis?:number;
  buildings?: ScenarioResult['building_layers'];
  blocks: LayerData;
  overlay?: LayerData;
  cascade?: boolean;
  values?: ScenarioResult['block_layers'][string];
  state: ScenarioState;
};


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
  blockDetail: (id:string, block:string, signal:AbortSignal) =>
    request<BlockDetail>(`/scenarios/${encodeURIComponent(id)}/blocks/${encodeURIComponent(block)}`,{signal}),
  scenarioLayer: (id:string, metric:string, state:ScenarioState, params:URLSearchParams, signal:AbortSignal) =>
    request<LayerData>(`/scenarios/${encodeURIComponent(id)}/layers/blocks?metric=${encodeURIComponent(metric)}&state=${state}&${params}`,{signal}),
  savedScenario: (id:string, signal:AbortSignal) =>
    request<ScenarioResult>(`/scenarios/${encodeURIComponent(id)}`, {signal}),
  environmentDetail: (id:string, metric:string, state:ServiceState, lon:number, lat:number, signal:AbortSignal) =>
    request<EnvironmentDetail>(`/scenarios/${encodeURIComponent(id)}/layers/environment?metric=${metric}&state=${state}&lon=${lon}&lat=${lat}`, {signal}),
  scenarioBuildings: (id: string, metric: string, state: ScenarioState, params: URLSearchParams, signal: AbortSignal) =>
    request<LayerData>(`/scenarios/${encodeURIComponent(id)}/layers/buildings?metric=${encodeURIComponent(metric)}&state=${state}&${params}`, {signal}),
  scenarioBlocks: (baseline: string, params: URLSearchParams, signal: AbortSignal) =>
    request<LayerData>(`/scenario-baselines/${encodeURIComponent(baseline)}/blocks?${params}`, {signal}),
  createAssignment: (baseline: string, blockIds: string[], testProfile?:string) =>
    request<ScenarioAssignment>('/scenario-assignments', {method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({baseline_id: baseline, block_ids: blockIds, generation: true,
        management_version:"project-3", test_profile:testProfile})}),
  scenarioProgress: (id:string,signal:AbortSignal) =>
    request<ScenarioProgress|null>('/scenario-progress/'+id,{signal,cache:'no-store'}),
  createScenario: (assignment: ScenarioAssignment, name: string, buildings: File, services?: File, keepServices = false,
                   progressId?:string) => {
    const body = new FormData();
    body.append('assignment_id', assignment.id);
    body.append('assignment_version', assignment.version);
    body.append('name', name);
    body.append('buildings', buildings);
    if (services) body.append('services', services);
    if (keepServices) body.append('keep_services', 'true');
    return request<ScenarioResult>('/scenarios'+(progressId?'?progress_id='+progressId:''), {method: 'POST', body});
  },
};

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Не удалось выполнить запрос';
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}
