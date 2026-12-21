import type {
  Incident,
  IncidentDetailResponse,
  IncidentEvidenceAlert,
  IncidentFilterParams,
  IncidentListResponse,
} from '../types/incident';

const MOCK_INCIDENTS: Incident[] = [
  {
    id: 'INC-20261109-001',
    title: 'Link Flap Bão cảnh báo cổng',
    severity: 'CRITICAL',
    status: 'OPEN',
    ruleName: 'RULE_LINK_FLAP_01 (v1.0)',
    device: 'SW-ACCESS-08',
    deviceIp: '10.10.5.8',
    interfaceName: 'GigabitEthernet0/0/24',
    alertCount: 2,
    noiseReductionPct: 85.7,
    firstSeen: '2026-11-09T03:04:12Z',
    lastSeen: '2026-11-09T03:05:00Z',
    canAcknowledge: false,
  },
  {
    id: 'INC-20261109-002',
    title: 'Mất kết nối BGP Peer tại Core Router',
    severity: 'HIGH',
    status: 'ACKNOWLEDGED',
    ruleName: 'RULE_BGP_DOWN_02 (v1.1)',
    device: 'RTR-CORE-01',
    deviceIp: '10.10.1.1',
    interfaceName: 'TenGigE0/1/0',
    alertCount: 0,
    noiseReductionPct: 0,
    firstSeen: '2026-11-09T04:10:00Z',
    lastSeen: '2026-11-09T04:12:30Z',
    canAcknowledge: false,
  },
  ...Array.from({ length: 8 }, (_, idx): Incident => {
    const num = String(idx + 3).padStart(3, '0');
    return {
      id: `INC-20261109-${num}`,
      title: `Cảnh báo suy hao quang tuyến #${num}`,
      severity: idx % 2 === 0 ? 'MEDIUM' : 'LOW',
      status: 'OPEN',
      ruleName: 'RULE_OPTICAL_RX_03 (v1.0)',
      device: `SW-DIST-0${(idx % 4) + 1}`,
      deviceIp: `10.10.2.${idx + 10}`,
      interfaceName: `GigabitEthernet0/0/${idx + 1}`,
      alertCount: 1,
      noiseReductionPct: 50,
      firstSeen: '2026-11-09T05:00:00Z',
      lastSeen: '2026-11-09T05:05:00Z',
      canAcknowledge: false,
    };
  }),
  {
    id: 'INC-20261109-011',
    title: 'Quá tải CPU trên Firewall Biên',
    severity: 'CRITICAL',
    status: 'OPEN',
    ruleName: 'RULE_CPU_SPIKE_04 (v1.0)',
    device: 'FW-EDGE-02',
    deviceIp: '10.10.9.2',
    interfaceName: 'mgmt0',
    alertCount: 2,
    noiseReductionPct: 75,
    firstSeen: '2026-11-09T06:00:00Z',
    lastSeen: '2026-11-09T06:02:15Z',
    canAcknowledge: false,
  },
];

const MOCK_EVIDENCE_BY_INCIDENT: Record<string, IncidentEvidenceAlert[]> = {
  'INC-20261109-001': [
    {
      id: 'ALT-1001',
      incidentId: 'INC-20261109-001',
      timestamp: '2026-11-09T03:04:12Z',
      severity: 'CRITICAL',
      device: 'SW-ACCESS-08',
      sourceIp: '10.10.5.8',
      interfaceName: 'GigabitEthernet0/0/24',
      message: 'Interface GigabitEthernet0/0/24 changed state to down',
      ruleId: 'RULE_LINK_FLAP_01',
    },
    {
      id: 'ALT-1002',
      incidentId: 'INC-20261109-001',
      timestamp: '2026-11-09T03:04:28Z',
      severity: 'HIGH',
      device: 'SW-ACCESS-08',
      sourceIp: '10.10.5.8',
      interfaceName: 'GigabitEthernet0/0/24',
      message: 'Interface GigabitEthernet0/0/24 changed state to up',
      ruleId: 'RULE_LINK_FLAP_01',
    },
  ],
  'INC-20261109-002': [],
  ...Object.fromEntries(
    Array.from({ length: 8 }, (_, idx) => {
      const num = String(idx + 3).padStart(3, '0');
      const incidentId = `INC-20261109-${num}`;
      return [
        incidentId,
        [
          {
            id: `ALT-10${num}`,
            incidentId,
            timestamp: '2026-11-09T05:00:00Z',
            severity: idx % 2 === 0 ? ('MEDIUM' as const) : ('LOW' as const),
            device: `SW-DIST-0${(idx % 4) + 1}`,
            sourceIp: `10.10.2.${idx + 10}`,
            interfaceName: `GigabitEthernet0/0/${idx + 1}`,
            message: `Optical RX power degraded on GigabitEthernet0/0/${idx + 1}`,
            ruleId: 'RULE_OPTICAL_RX_03',
          },
        ],
      ];
    })
  ),
  'INC-20261109-011': [
    {
      id: 'ALT-1011-1',
      incidentId: 'INC-20261109-011',
      timestamp: '2026-11-09T06:00:00Z',
      severity: 'CRITICAL',
      device: 'FW-EDGE-02',
      sourceIp: '10.10.9.2',
      interfaceName: 'mgmt0',
      message: 'CPU utilization exceeded 95% threshold for 60s',
      ruleId: 'RULE_CPU_SPIKE_04',
    },
    {
      id: 'ALT-1011-2',
      incidentId: 'INC-20261109-011',
      timestamp: '2026-11-09T06:02:15Z',
      severity: 'HIGH',
      device: 'FW-EDGE-02',
      sourceIp: '10.10.9.2',
      interfaceName: 'mgmt0',
      message: 'Packet drop detected on ingress queue',
      ruleId: 'RULE_CPU_SPIKE_04',
    },
  ],
};

const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export const incidentService = {
  async getIncidents(
    params: IncidentFilterParams = {},
    signal?: AbortSignal
  ): Promise<IncidentListResponse> {
    await delay(250);
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const { search = '', severity = 'ALL', status = 'ALL', page = 1, pageSize = 10 } = params;
    const normalizedSearch = search.trim().toLowerCase();

    const filtered = MOCK_INCIDENTS.filter((item) => {
      const matchSearch =
        !normalizedSearch ||
        item.id.toLowerCase().includes(normalizedSearch) ||
        item.title.toLowerCase().includes(normalizedSearch) ||
        item.device.toLowerCase().includes(normalizedSearch);
      const matchSeverity = severity === 'ALL' || item.severity === severity;
      const matchStatus = status === 'ALL' || item.status === status;
      return matchSearch && matchSeverity && matchStatus;
    });

    const start = (page - 1) * pageSize;
    return {
      items: filtered.slice(start, start + pageSize),
      total: filtered.length,
      page,
      pageSize,
    };
  },

  async getIncidentDetail(
    incidentId: string,
    signal?: AbortSignal
  ): Promise<IncidentDetailResponse> {
    await delay(250);
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const incident = MOCK_INCIDENTS.find((item) => item.id === incidentId);
    if (!incident) {
      throw new Error(`Không tìm thấy sự cố với ID: ${incidentId}`);
    }

    return {
      incident,
      evidenceAlerts: MOCK_EVIDENCE_BY_INCIDENT[incidentId] ?? [],
    };
  },
};
