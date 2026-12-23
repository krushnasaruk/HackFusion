export type Role = "student" | "officer" | "supervisor" | "admin" | "ai_system";
export type Channel = "telegram" | "whatsapp" | "web" | "api";
export type Language = "en" | "hi" | "mr";
export type UrgencyLevel = "low" | "normal" | "high" | "urgent";
export type RoutingStatus = "pending_routing" | "awaiting_officer" | "assigned";
export type AssignmentSource =
  | "automatic_policy"
  | "automatic_reclassification"
  | "manual_supervisor"
  | "manual_officer"
  | "unassigned_fallback"
  | "officer_unassigned";
export type ComplaintStatus =
  | "awaiting_review"
  | "under_review"
  | "clarification_requested"
  | "resolution_proposed"
  | "resolved"
  | "reopened"
  | "closed";
export type RiskLevel = "low" | "moderate" | "high" | "critical" | "insufficient_evidence";

export interface AuthSession {
  accessToken: string;
  actorId: string;
  role: Role;
  departmentCode: string | null;
  scopes: string[];
  expiresAtMs: number;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  actor_id: string;
  role: Role;
  department_code: string | null;
  scopes: string[];
}

export interface CitizenChallengeResponse {
  challenge_id: string;
  complaint_id: string;
  originating_channel: Channel;
  expires_in_seconds: number;
  delivery_status: string;
}

export interface RealtimeTicketResponse {
  ticket: string;
  expires_in: number;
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
  routing_status?: RoutingStatus;
  routing_failure_reason?: string | null;
  version?: number;
  incident_id: string | null;
  sla_risk_level: string | null;
  sla_breach_probability: number | null;
  is_already_overdue: boolean;
  dispute_count: number;
  sentiment_label?: "positive" | "neutral" | "negative" | "urgent_distressed" | null;
  sentiment_confidence?: number | null;
  sentiment_provider?: string | null;
  sentiment_analyzed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CommunicationEntry {
  id: string;
  complaint_id: string;
  entry_type:
    | "internal_note"
    | "clarification_request"
    | "clarification_response"
    | "resolution_proposal"
    | "resolution_dispute"
    | "escalation_note";
  visibility: "staff_only" | "citizen_visible";
  author_actor_type: "user" | "system" | "ai_system";
  author_actor_id: string;
  body: string;
  created_at: string;
}

export interface PolicyDecision {
  decision_id: string;
  policy_version: string;
  category_code: string | null;
  sla_days: number | null;
  selected_department: {
    department_code: string;
    department_name: string;
    jurisdiction: string;
  } | null;
  requires_human_review: boolean;
  identity_hiding_required: boolean;
  sensitive: boolean;
  auto_resolution_allowed: boolean;
  permitted_actions: string[];
  blocked_actions: string[];
  decision_reasons: string[];
  created_at: string;
}

export interface SLAPrediction {
  prediction_id: string;
  complaint_id: string;
  prediction_status: "completed" | "insufficient_data" | "unavailable";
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
  prediction_timestamp: string;
  prediction_note: string;
}

export interface DuplicateCandidate {
  id: string;
  complaint_id: string;
  candidate_complaint_id: string;
  candidate_incident_id: string | null;
  outcome: string;
  candidate_score: number;
  explanation: string;
  requires_officer_review: boolean;
}

export interface IncidentRecord {
  incident_id: string;
  incident_reference: string;
  title: string;
  category_code: string;
  jurisdiction: string;
  locality: string | null;
  status: "open" | "monitoring" | "resolved" | "closed";
  first_reported_at: string;
  last_reported_at: string;
  complaint_count: number;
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
  status: "pending_review" | "approved" | "rejected" | "dismissed";
  reviewed_by_actor_id: string | null;
  review_notes: string | null;
  reviewed_at: string | null;
  source_component: string;
  created_at: string;
}

export interface AuditEntryItem {
  audit_id: string;
  actor_type: "user" | "system" | "ai_system";
  actor_id: string;
  action: string;
  timestamp: string;
  reason: string | null;
  component_id: string | null;
  metadata: Record<string, unknown>;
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
  routing_status?: RoutingStatus;
  routing_failure_reason?: string | null;
  version?: number;
  resolution_summary: string | null;
  resolution_proposed_by: string | null;
  resolution_proposed_at: string | null;
  citizen_resolution_confirmed_at: string | null;
  dispute_count: number;
  last_disputed_at: string | null;
  last_dispute_reason: string | null;
  sentiment_label?: "positive" | "neutral" | "negative" | "urgent_distressed" | null;
  sentiment_confidence?: number | null;
  sentiment_provider?: string | null;
  sentiment_analyzed_at?: string | null;
  created_at: string;
  updated_at: string;
  policy_decisions: PolicyDecision[];
  communications: CommunicationEntry[];
  audit_entries: AuditEntryItem[];
  sla_prediction: SLAPrediction | null;
  historical_evidence: {
    result_count: number;
    evidence_summary: {
      narrative_summary: string;
      limitations: string[];
    };
    results: Array<{
      historical_case_id: string;
      category_code: string;
      summary: string;
      sanitized_excerpt: string;
      locality: string | null;
      resolution_status: string;
      is_sensitive: boolean;
      similarity_score?: number;
      combined_score?: number;
    }>;
  } | null;
  related_candidates: {
    candidates: DuplicateCandidate[];
  } | null;
  incidents: IncidentRecord[];
  recommendations: ProactiveRecommendation[];
  assignment_history?: ComplaintAssignmentItem[];
}

export interface SLAOverviewResponse {
  active_model_version: string;
  is_experimental: boolean;
  total_active_complaints: number;
  already_overdue_count: number;
  approaching_sla_deadline_count: number;
  likely_to_breach_count: number;
  insufficient_data_count: number;
  risk_distribution: Record<string, number>;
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
  telemetry: {
    ai_failures: number;
    notification_failures: number;
    webhook_failures: number;
    sla_prediction_failures: number;
    embedding_failures: number;
    retrieval_failures: number;
    worker_status: string;
    worker_last_heartbeat: string | null;
    worker_iterations?: number;
    worker_stale?: boolean;
    worker_heartbeat_age_seconds?: number;
    recent_failures?: Array<{ category: string; error_code: string; timestamp: string }>;
  };
  readiness_warnings: string[];
  checked_at: string;
}

export interface NotificationItem {
  notification_id: string;
  complaint_id: string | null;
  recipient_channel: string;
  recipient_masked: string;
  event_type: string;
  language: Language;
  subject: string;
  body: string;
  is_sensitive_redacted: boolean;
  delivery_status: string;
  read_at: string | null;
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

export interface CitizenComplaintDetail extends CitizenComplaintSummary {
  description: string;
  resolution_proposed_at: string | null;
  citizen_resolution_confirmed_at: string | null;
  last_disputed_at: string | null;
  last_dispute_reason: string | null;
  updates: CommunicationEntry[];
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

export interface DepartmentItem {
  department_code: string;
  department_name: string;
  jurisdiction: string;
  taluka: string | null;
  is_active: boolean;
}

export interface DepartmentListResponse {
  items: DepartmentItem[];
  total: number;
}

export interface CategorySummaryItem {
  category_code: string;
  category_name: string;
  subcategory_code: string | null;
  subcategory_name: string | null;
  is_sensitive: boolean;
  requires_identity_hiding: boolean;
  requires_human_review: boolean;
  default_sla_days: number;
  is_active: boolean;
  is_temporary: boolean;
}

export interface CategoryListResponse {
  items: CategorySummaryItem[];
  total: number;
}

export interface DepartmentOfficerItem {
  officer_id: string;
  display_name: string;
  department_code: string;
  jurisdiction: string | null;
  taluka: string | null;
  category_specializations: string[];
  is_supervisor: boolean;
  is_active: boolean;
  is_available: boolean;
  max_active_workload: number;
  source_version: string;
  created_at: string;
  updated_at: string;
}

export interface OfficerListResponse {
  items: DepartmentOfficerItem[];
  total: number;
}

export interface OfficerWorkloadItem {
  officer: DepartmentOfficerItem;
  active_complaint_count: number;
  pending_complaint_count: number;
  overdue_complaint_count: number;
  urgent_complaint_count: number;
  utilization_ratio: number;
  is_at_capacity: boolean;
}

export interface DepartmentWorkloadItem {
  department_code: string;
  department_name: string;
  is_active: boolean;
  total_active_complaints: number;
  awaiting_officer_count: number;
  overdue_count: number;
  urgent_count: number;
  active_officers_count: number;
  available_officers_count: number;
  total_capacity: number;
  available_capacity: number;
  workload_imbalance_detected: boolean;
}

export interface WorkloadsDashboardResponse {
  officers: OfficerWorkloadItem[];
  departments: DepartmentWorkloadItem[];
}

export interface ComplaintAssignmentItem {
  assignment_id: string;
  complaint_id: string;
  previous_department_code: string | null;
  new_department_code: string | null;
  previous_officer_id: string | null;
  new_officer_id: string | null;
  assignment_source: AssignmentSource;
  routing_status: RoutingStatus;
  reason: string;
  internal_remark: string | null;
  actor_type: "user" | "system" | "ai_system";
  actor_id: string;
  policy_decision_id: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface OfficerImportSummary {
  officers_upserted: number;
  source_version: string;
  officer_ids: string[];
}
