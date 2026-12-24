export type Role = "student" | "officer" | "supervisor" | "admin";
export type Channel = "web" | "telegram" | "whatsapp";
export type Language = "en" | "hi" | "mr";
export type UrgencyLevel = "low" | "normal" | "high" | "urgent";
export type RiskLevel = "low" | "moderate" | "high" | "critical" | "unknown";

export type ComplaintStatus =
  | "submitted"
  | "awaiting_review"
  | "under_review"
  | "assigned"
  | "in_progress"
  | "awaiting_citizen_clarification"
  | "clarification_requested"
  | "resolution_proposed"
  | "resolved"
  | "reopened"
  | "escalated"
  | "closed"
  | "rejected";

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  actor_id: string;
  role: Role;
  department_code: string | null;
  scopes: string[];
}

export interface AuthSession {
  accessToken: string;
  actorId: string;
  role: Role;
  departmentCode: string | null;
  scopes: string[];
  expiresAtMs: number;
}

export interface CitizenChallengeResponse {
  challenge_id: string;
  complaint_id: string;
  originating_channel: Channel;
  expires_in_seconds: number;
  delivery_status: string;
}

export interface RealtimeEventPayload {
  event_id: string;
  sequence: number;
  event_type: string;
  timestamp: string;
  complaint_id: string | null;
  department_code: string | null;
  incident_id: string | null;
  payload: Record<string, unknown>;
}

export interface NotificationItem {
  notification_id: string;
  complaint_id: string | null;
  recipient_channel: string;
  recipient_masked: string;
  event_type: string;
  template_key: string;
  language: Language;
  subject: string;
  body: string;
  is_sensitive_redacted: boolean;
  delivery_status: string;
  attempt_count: number;
  last_error_code: string | null;
  read_at: string | null;
  sent_at: string | null;
  created_at: string;
}

export interface NotificationListResponse {
  items: NotificationItem[];
  unread_count: number;
}

export interface NotificationPreferences {
  channel: Channel;
  preferred_language: Language;
  in_app_enabled: boolean;
  telegram_enabled: boolean;
  whatsapp_enabled: boolean;
  email_enabled: boolean;
  sms_enabled: boolean;
  updated_at: string;
}

export interface ComplaintCommunication {
  id: string;
  complaint_id: string;
  entry_type: string;
  visibility: string;
  author_actor_type: string;
  author_actor_id: string;
  body: string;
  created_at: string;
}

export interface CitizenComplaintSummary {
  complaint_id: string;
  originating_channel: Channel;
  language: Language;
  category_code: string;
  category_label: string;
  location: string;
  urgency: UrgencyLevel;
  status: ComplaintStatus;
  resolution_summary: string | null;
  dispute_count: number;
  created_at: string;
  updated_at: string;
}

export interface CitizenComplaintDetail {
  complaint_id: string;
  originating_channel: Channel;
  language: Language;
  category_code: string;
  category_label: string;
  description: string;
  location: string;
  urgency: UrgencyLevel;
  status: ComplaintStatus;
  resolution_summary: string | null;
  resolution_proposed_at: string | null;
  citizen_resolution_confirmed_at: string | null;
  dispute_count: number;
  last_disputed_at: string | null;
  last_dispute_reason: string | null;
  created_at: string;
  updated_at: string;
  updates: ComplaintCommunication[];
}

export interface StaffComplaintListItem {
  complaint_id: string;
  originating_channel: Channel;
  masked_reporter_ref: string;
  language: Language;
  category_code: string;
  category_label: string;
  location: string;
  urgency: UrgencyLevel;
  status: ComplaintStatus;
  is_sensitive: boolean;
  requires_human_review: boolean;
  requires_identity_hiding: boolean;
  assigned_department_code: string | null;
  assigned_officer_id: string | null;
  incident_id: string | null;
  sla_risk_level: string | null;
  sla_breach_probability: number | null;
  is_already_overdue: boolean;
  dispute_count: number;
  created_at: string;
  updated_at: string;
}

export interface DepartmentCandidate {
  department_code: string;
  department_name?: string;
  jurisdiction?: string;
  taluka?: string | null;
  priority?: number;
  is_primary?: boolean;
}

export interface PolicyDecisionRecord {
  decision_id: string;
  complaint_id: string | null;
  policy_version: string;
  category_code: string | null;
  subcategory_code: string | null;
  jurisdiction: string | null;
  taluka: string | null;
  confidence_input: number | null;
  confidence_threshold: number;
  sla_days: number | null;
  department_candidates: DepartmentCandidate[];
  selected_department: DepartmentCandidate | null;
  requires_human_review: boolean;
  identity_hiding_required: boolean;
  sensitive: boolean;
  auto_resolution_allowed: boolean;
  permitted_actions: unknown[];
  blocked_actions: unknown[];
  decision_reasons: string[];
  identity_protection_applied: boolean;
  requested_by_actor_id: string;
  requested_by_actor_type: string;
  requested_by_component_id: string | null;
  evaluated_by_component: string;
  created_at: string;
}

export interface AuditEntryRecord {
  audit_id: string;
  complaint_id: string | null;
  actor_type: string;
  actor_id: string;
  action: string;
  timestamp: string;
  reason: string | null;
  component_id: string | null;
  confidence: number | null;
  request_id: string | null;
  metadata: Record<string, unknown>;
}

export interface SLAPrediction {
  prediction_id: string;
  complaint_id: string;
  prediction_status: string;
  predicted_resolution_days: number | null;
  sla_target_days: number | null;
  sla_breach_probability: number | null;
  resolution_within_sla_probability: number | null;
  risk_level: RiskLevel;
  estimated_delay_days: number | null;
  estimated_delay_range_days: [number, number] | null;
  is_already_overdue: boolean;
  is_experimental: boolean;
  contributing_factors: string[];
  insufficient_data_reason: string | null;
  model_version: string;
  feature_schema_version: string;
  prediction_timestamp: string;
  prediction_note: string;
}

export interface HistoricalSearchHit {
  historical_case_id: string;
  category_code: string;
  subcategory_code: string | null;
  summary: string;
  sanitized_excerpt: string;
  locality: string | null;
  landmark: string | null;
  jurisdiction: string;
  taluka: string | null;
  reported_at: string;
  resolved_at: string | null;
  resolution_status: string;
  resolution_summary: string | null;
  source_type: string;
  is_synthetic: boolean;
  is_sensitive: boolean;
  similarity_score: number;
  geographic_match: boolean;
  category_match: boolean;
  combined_score: number;
  score_signals: Record<string, number>;
  untrusted_content_sanitized: boolean;
}

export interface HistoricalEvidenceResponse {
  query_id: string;
  rag_enabled: boolean;
  embedding_model: string;
  embedding_dimensions: number;
  results: HistoricalSearchHit[];
  evidence_summary: { narrative_summary?: string; [key: string]: unknown };
  result_count: number;
  created_at: string;
}

export interface DuplicateCandidate {
  id: string;
  complaint_id: string;
  candidate_complaint_id: string;
  candidate_incident_id: string | null;
  outcome: string;
  candidate_score: number;
  signals: Record<string, unknown>;
  explanation: string;
  requires_officer_review: boolean;
  detected_by_actor: string;
  created_at: string;
  updated_at: string;
}

export interface DuplicateCheckResponse {
  execution_id: string | null;
  complaint_id: string;
  candidates: DuplicateCandidate[];
  suggested_incident: IncidentRecord | null;
  requires_officer_review: boolean;
  auto_merged_or_rejected: boolean;
  checked_at: string;
}

export interface IncidentRecord {
  incident_id: string;
  incident_reference: string;
  title: string;
  category_code: string;
  subcategory_code: string | null;
  jurisdiction: string;
  taluka: string | null;
  locality: string | null;
  status: string;
  first_reported_at: string;
  last_reported_at: string;
  complaint_count: number;
  created_at: string;
  updated_at: string;
}

export interface ProactiveRecommendation {
  recommendation_id: string;
  recommendation_type: string;
  target_type: string;
  target_id: string;
  complaint_id: string | null;
  department_code: string | null;
  incident_id: string | null;
  risk_level: RiskLevel;
  title: string;
  reason: string;
  supporting_evidence: Record<string, unknown>;
  requires_human_authorization: boolean;
  status: string;
  reviewed_by_actor_id: string | null;
  review_notes: string | null;
  reviewed_at: string | null;
  source_component: string;
  model_version: string | null;
  created_at: string;
  updated_at: string;
}

export interface StaffComplaintDetail {
  complaint_id: string;
  originating_channel: Channel;
  masked_reporter_ref: string;
  language: Language;
  category_code: string;
  category_label: string;
  description: string;
  location: string;
  urgency: UrgencyLevel;
  status: ComplaintStatus;
  assigned_department_code: string | null;
  assigned_officer_id: string | null;
  assigned_at: string | null;
  resolution_summary: string | null;
  resolution_proposed_by: string | null;
  resolution_proposed_at: string | null;
  citizen_resolution_confirmed_at: string | null;
  dispute_count: number;
  last_disputed_at: string | null;
  last_dispute_reason: string | null;
  created_at: string;
  updated_at: string;
  policy_decisions: PolicyDecisionRecord[];
  communications: ComplaintCommunication[];
  audit_entries: AuditEntryRecord[];
  sla_prediction: SLAPrediction | null;
  historical_evidence: HistoricalEvidenceResponse | null;
  related_candidates: DuplicateCheckResponse | null;
  incidents: IncidentRecord[];
  recommendations: ProactiveRecommendation[];
}

export interface OfficerDashboardSummary {
  total_complaints: number;
  open_complaints: number;
  pending_complaints: number;
  resolved_complaints: number;
  overdue_complaints: number;
  high_risk_complaints: number;
  active_incidents: number;
  awaiting_human_review: number;
  pending_recommendations: number;
  reopened_complaints: number;
  computed_at: string;
}

export interface SLAAnalyticsItem {
  complaint_id: string;
  category_code: string;
  status: ComplaintStatus;
  urgency: UrgencyLevel;
  sla_target_days: number;
  elapsed_days: number;
  hours_remaining: number;
  is_already_overdue: boolean;
  is_approaching_deadline: boolean;
  prediction: SLAPrediction;
}

export interface SLAOverviewResponse {
  generated_at: string;
  active_model_version: string;
  is_experimental: boolean;
  total_active_complaints: number;
  already_overdue_count: number;
  approaching_sla_deadline_count: number;
  likely_to_breach_count: number;
  insufficient_data_count: number;
  risk_distribution: Record<string, number>;
  items: SLAAnalyticsItem[];
  note: string;
}

export interface DepartmentAnalyticsItem {
  department_code: string;
  department_name: string | null;
  window_days: number;
  open_complaints: number;
  pending_complaints: number;
  overdue_complaints: number;
  historical_total_cases: number;
  historical_resolved_sample_size: number;
  average_resolution_days: number | null;
  median_resolution_days: number | null;
  sla_breach_rate: number | null;
  predicted_workload_risk: RiskLevel;
  ranking_eligible: boolean;
  sample_sufficiency_note: string;
  category_distribution: Record<string, number>;
  incident_concentration_count: number;
}

export interface TrendItem {
  trend_type: string;
  subject_key: string;
  category_code: string;
  locality: string | null;
  jurisdiction: string | null;
  window_days: number;
  recent_count: number;
  previous_count: number;
  post_resolution_repeat_count: number;
  growth_ratio: number | null;
  sufficient_evidence: boolean;
  summary: string;
  limitations: string[];
}

export interface DriftFeatureReport {
  feature_name: string;
  psi: number | null;
  status: string;
  baseline_mean: number | null;
  recent_mean: number | null;
}

export interface ModelDriftReport {
  model_version: string;
  sample_count: number;
  minimum_required_samples: number;
  sufficient_samples: boolean;
  overall_status: string;
  feature_reports: DriftFeatureReport[];
  note: string;
}

export interface OperationalTelemetry {
  ai_failures: number;
  notification_failures: number;
  webhook_failures: number;
  sla_prediction_failures: number;
  embedding_failures: number;
  retrieval_failures: number;
  worker_status: string;
  worker_last_heartbeat: string | null;
  worker_iterations: number;
  worker_stale: boolean;
  recent_failures: Array<{ error_code?: string; [key: string]: unknown }>;
}

export interface OperationalStatus {
  environment: string;
  database_status: string;
  database_backend: string;
  ai_provider: string;
  embedding_provider: string;
  telegram_configured: boolean;
  whatsapp_provider: string;
  whatsapp_configured: boolean;
  langfuse_enabled: boolean;
  langfuse_configured: boolean;
  notifications_enabled: boolean;
  rate_limit_enabled: boolean;
  failed_notifications_persisted: number;
  failed_webhooks_persisted: number;
  telemetry: OperationalTelemetry;
  readiness_warnings: string[];
  checked_at: string;
}

export interface DepartmentItem {
  department_code: string;
  department_name: string;
  description: string;
  jurisdiction: string;
  taluka: string | null;
  is_active: boolean;
  contact_channel_metadata: Record<string, unknown>;
  mock_webhook_endpoint: string | null;
  source_version: string;
  created_at: string;
  updated_at: string;
}

export interface DepartmentListResponse {
  items: DepartmentItem[];
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface CategoryItem {
  category_code: string;
  category_name: string;
  subcategory_code: string | null;
  subcategory_name: string | null;
  description: string;
  is_sensitive: boolean | null;
  requires_identity_hiding: boolean | null;
  requires_human_review: boolean;
  auto_resolution_allowed: boolean;
  default_sla_days: number | null;
  is_active: boolean;
  is_temporary: boolean;
  source_version: string;
}

export interface CategoryListResponse {
  items: CategoryItem[];
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface ObservatoryNode {
  component_id: string;
  label: string;
  component_type: string;
  purpose: string;
  layer: number;
  provider: string | null;
  model: string | null;
  health: string;
  execution_count: number;
  error_count: number;
  error_rate: number;
  avg_latency_ms: number | null;
  last_status: string | null;
  last_executed_at: string | null;
  upstream_ids: string[];
  downstream_ids: string[];
  config_metadata: Record<string, unknown>;
}

export interface ObservatoryEdge {
  edge_id: string;
  source: string;
  target: string;
  relation_type: string;
  label: string;
}

export interface ObservatoryTopologyResponse {
  nodes: ObservatoryNode[];
  edges: ObservatoryEdge[];
  total_executions: number;
  active_executions: number;
  completed_executions: number;
  failed_executions: number;
  total_prompt_tokens: number | null;
  total_completion_tokens: number | null;
  token_telemetry_available: boolean;
  cost_telemetry_available: boolean;
  checked_at: string;
}

export interface ExecutionSummaryItem {
  execution_id: string;
  correlation_id: string | null;
  complaint_id: string | null;
  status: string;
  span_count: number;
  components: string[];
  total_latency_ms: number | null;
  total_tokens: number | null;
  human_review_required: boolean | null;
  started_at: string;
  completed_at: string | null;
}

export interface ExecutionListResponse {
  items: ExecutionSummaryItem[];
  total: number;
}

export interface ExecutionSpan {
  event_id: string;
  execution_id: string;
  correlation_id: string | null;
  complaint_id: string | null;
  span_id: string | null;
  parent_span_id: string | null;
  component_id: string;
  component_type: string;
  event_type: string;
  status: string;
  provider_name: string | null;
  model_name: string | null;
  latency_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  input_summary: Record<string, unknown>;
  output_summary: Record<string, unknown>;
  error_code: string | null;
  error_detail: string | null;
  started_at: string;
  completed_at: string | null;
}

export interface ExecutionDetailResponse {
  execution_id: string;
  correlation_id: string | null;
  complaint_id: string | null;
  status: string;
  spans: ExecutionSpan[];
  active_edge_ids: string[];
  participating_components: string[];
  policy_summary: Record<string, unknown> | null;
  human_review_required: boolean | null;
  started_at: string;
  completed_at: string | null;
}
