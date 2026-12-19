export type IncidentSeverity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW' | 'INFO';

export type IncidentStatus = 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED';

export interface IncidentEvidenceAlert {
  id: string;
  incidentId: string;
  timestamp: string;
  severity: IncidentSeverity;
  device: string;
  sourceIp?: string;
  interfaceName?: string;
  message: string;
  ruleId?: string;
}

export interface Incident {
  id: string;
  title: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  ruleName: string;
  device: string;
  deviceIp?: string;
  interfaceName?: string;
  alertCount: number;
  noiseReductionPct?: number;
  firstSeen: string;
  lastSeen: string;
  canAcknowledge?: boolean;
}

export interface IncidentFilterParams {
  search?: string;
  severity?: IncidentSeverity | 'ALL';
  status?: IncidentStatus | 'ALL';
  page?: number;
  pageSize?: number;
}

export interface IncidentListResponse {
  items: Incident[];
  total: number;
  page: number;
  pageSize: number;
}

export interface IncidentDetailResponse {
  incident: Incident;
  evidenceAlerts: IncidentEvidenceAlert[];
}
