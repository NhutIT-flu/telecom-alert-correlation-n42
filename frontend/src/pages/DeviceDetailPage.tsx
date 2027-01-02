import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Check,
  CheckCircle2,
  Clock,
  Copy,
  KeyRound,
  Plus,
  RefreshCw,
  Search,
  Server,
  ShieldAlert,
  X,
} from 'lucide-react';
import type {
  DeviceChannel,
  DeviceRecord,
  DeviceStatus,
} from '../types/correlation';
import { deviceService } from '../services';
import {
  classifyApiError,
  isRequestCanceled,
  type ClassifiedApiError,
} from '../services/api';
import { ApiErrorBanner, DataSourceBadge } from '../components/common';
import { useAuth } from '../context/useAuth';

type StatusFilter = 'all' | DeviceStatus;
type ChannelFilter = 'all' | DeviceChannel;

function fmtTime(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('vi-VN', { hour12: false });
}

function isClockVerified(device: DeviceRecord): boolean {
  const policy = device.time_policy;
  if (!policy?.clock_verified) return false;
  if (!policy.verified_until) return true;
  const expiry = new Date(policy.verified_until).getTime();
  return !Number.isNaN(expiry) && expiry > Date.now();
}

export const DeviceDetailPage: React.FC = () => {
  const { isAdmin } = useAuth();
  const [devices, setDevices] = useState<DeviceRecord[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<ClassifiedApiError | null>(null);

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [channelFilter, setChannelFilter] = useState<ChannelFilter>('all');
  const [searchTerm, setSearchTerm] = useState<string>('');

  const [showCreateForm, setShowCreateForm] = useState<boolean>(false);
  const [newHostname, setNewHostname] = useState<string>('');
  const [newVendor, setNewVendor] = useState<string>('cisco');
  const [newIps, setNewIps] = useState<string>('');
  const [newChannels, setNewChannels] = useState<DeviceChannel[]>(['api', 'file']);
  const [creating, setCreating] = useState<boolean>(false);

  const [oneTimeToken, setOneTimeToken] = useState<string | null>(null);
  const [copiedToken, setCopiedToken] = useState<boolean>(false);

  const [selectedDevice, setSelectedDevice] = useState<DeviceRecord | null>(null);
  const [drawerBusy, setDrawerBusy] = useState<boolean>(false);
  const [actionMsg, setActionMsg] = useState<{ type: 'success' | 'error'; text: string } | null>(
    null
  );

  const loadDevices = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await deviceService.listDevices({}, signal);
      if (signal?.aborted) return;
      setDevices(res.items ?? []);
    } catch (err) {
      if (signal?.aborted || isRequestCanceled(err)) return;
      const classified = classifyApiError(err);
      setDevices([]);
      setSelectedDevice(null);
      setError(classified);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        void loadDevices(controller.signal);
      }
    });
    return () => controller.abort();
  }, [loadDevices]);

  const kpis = useMemo(() => {
    const total = devices.length;
    const active = devices.filter((d) => d.status === 'active').length;
    const verified = devices.filter(isClockVerified).length;
    const udp = devices.filter((d) => d.channels.includes('udp')).length;
    const api = devices.filter((d) => d.channels.includes('api')).length;
    const file = devices.filter((d) => d.channels.includes('file')).length;
    return { total, active, disabled: total - active, verified, udp, api, file };
  }, [devices]);

  const filteredDevices = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return devices.filter((d) => {
      if (statusFilter !== 'all' && d.status !== statusFilter) return false;
      if (channelFilter !== 'all' && !d.channels.includes(channelFilter)) return false;
      if (!q) return true;
      return (
        d.hostname.toLowerCase().includes(q) ||
        d.vendor.toLowerCase().includes(q) ||
        d.allowed_ips.some((ip) => ip.toLowerCase().includes(q))
      );
    });
  }, [channelFilter, devices, searchTerm, statusFilter]);

  const toggleNewChannel = (ch: DeviceChannel) => {
    setNewChannels((prev) =>
      prev.includes(ch) ? prev.filter((item) => item !== ch) : [...prev, ch]
    );
  };

  const handleCreateDevice = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newHostname.trim() || newChannels.length === 0) return;
    setCreating(true);
    setActionMsg(null);
    try {
      const ips = newIps
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await deviceService.createDevice({
        hostname: newHostname.trim(),
        vendor: newVendor,
        allowed_ips: ips,
        channels: newChannels,
      });
      setOneTimeToken(created.device_token);
      setNewHostname('');
      setNewIps('');
      setShowCreateForm(false);
      setActionMsg({
        type: 'success',
        text: `Đã đăng ký thiết bị ${created.hostname} thành công.`,
      });
      await loadDevices();
    } catch (err) {
      setActionMsg({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setCreating(false);
    }
  };

  const handleToggleStatus = async (device: DeviceRecord) => {
    setDrawerBusy(true);
    setActionMsg(null);
    const nextStatus: DeviceStatus = device.status === 'active' ? 'disabled' : 'active';
    try {
      const updated = await deviceService.updateDevice(device.device_id, {
        status: nextStatus,
      });
      setSelectedDevice(updated);
      setDevices((prev) =>
        prev.map((item) => (item.device_id === updated.device_id ? updated : item))
      );
      setActionMsg({
        type: 'success',
        text: `Đã chuyển trạng thái ${updated.hostname} sang ${updated.status}.`,
      });
    } catch (err) {
      setActionMsg({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setDrawerBusy(false);
    }
  };

  const handleRotateToken = async (device: DeviceRecord) => {
    setDrawerBusy(true);
    setActionMsg(null);
    try {
      const res = await deviceService.rotateToken(device.device_id);
      setOneTimeToken(res.device_token);
      setActionMsg({
        type: 'success',
        text: `Đã xoay token mới cho ${res.hostname} (chỉ hiển thị 1 lần).`,
      });
      await loadDevices();
    } catch (err) {
      setActionMsg({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setDrawerBusy(false);
    }
  };

  const handleCopyToken = async () => {
    if (!oneTimeToken) return;
    try {
      await navigator.clipboard.writeText(oneTimeToken);
      setCopiedToken(true);
      setTimeout(() => setCopiedToken(false), 2000);
    } catch {
      // Ignore clipboard failure
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex flex-wrap items-center gap-2">
            <Server className="w-5 h-5 text-cyan-400" />
            <span>Danh bạ &amp; Tra cứu thiết bị (Device Registry)</span>
            <DataSourceBadge mode="api" />
          </h2>
          <p className="text-sm text-slate-400">
            Đồng bộ trực tiếp từ <code className="text-slate-300">GET /api/v1/devices</code> —
            quản lý trạng thái, kênh nạp, IP allowlist và chính sách thời gian.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {isAdmin && (
            <button
              type="button"
              onClick={() => setShowCreateForm((v) => !v)}
              className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-semibold transition"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Đăng ký thiết bị</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => loadDevices()}
            disabled={loading}
            className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Tải lại</span>
          </button>
        </div>
      </div>

      {/* 4 KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="text-xs text-slate-400 uppercase">Tổng thiết bị</div>
          <div className="text-2xl font-bold font-mono text-white mt-1">{kpis.total}</div>
          <div className="text-xs text-slate-500 mt-0.5">Đã đăng ký trên backend</div>
        </div>
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="text-xs text-slate-400 uppercase">Đang hoạt động</div>
          <div className="text-2xl font-bold font-mono text-emerald-400 mt-1">{kpis.active}</div>
          <div className="text-xs text-slate-500 mt-0.5">{kpis.disabled} vô hiệu hóa</div>
        </div>
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="text-xs text-slate-400 uppercase">Đồng hồ xác minh</div>
          <div className="text-2xl font-bold font-mono text-cyan-400 mt-1">{kpis.verified}</div>
          <div className="text-xs text-slate-500 mt-0.5">
            {kpis.total - kpis.verified} chưa xác minh
          </div>
        </div>
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="text-xs text-slate-400 uppercase">Phân bố kênh</div>
          <div className="text-2xl font-bold font-mono text-white mt-1">{kpis.udp} UDP</div>
          <div className="text-xs text-slate-500 mt-0.5">
            {kpis.api} REST API · {kpis.file} File
          </div>
        </div>
      </div>

      {/* One-Time Token Banner */}
      {oneTimeToken && (
        <div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-sm font-semibold text-amber-300">
              Token thiết bị (chỉ hiển thị một lần)
            </span>
            <button
              type="button"
              onClick={() => setOneTimeToken(null)}
              className="text-xs text-slate-400 hover:text-white"
            >
              Ẩn
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="px-3 py-1.5 rounded bg-black/50 border border-white/10 font-mono text-xs text-amber-200 select-all">
              {oneTimeToken}
            </code>
            <button
              type="button"
              onClick={handleCopyToken}
              className="inline-flex items-center space-x-1 px-3 py-1.5 rounded bg-amber-500/20 hover:bg-amber-500/30 text-amber-200 text-xs font-medium transition"
            >
              {copiedToken ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              <span>{copiedToken ? 'Đã chép' : 'Sao chép'}</span>
            </button>
          </div>
        </div>
      )}

      {actionMsg && (
        <div
          className={`p-3 rounded-xl text-xs border ${
            actionMsg.type === 'success'
              ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-300'
              : 'bg-rose-500/15 border-rose-500/30 text-rose-300'
          }`}
        >
          {actionMsg.text}
        </div>
      )}

      {/* Create Device Form */}
      {showCreateForm && (
        <form
          onSubmit={handleCreateDevice}
          className="p-5 rounded-xl bg-[#141619] border border-cyan-500/30 grid grid-cols-1 md:grid-cols-4 gap-4 items-end"
        >
          <div>
            <label className="block text-xs text-slate-400 mb-1">Hostname</label>
            <input
              type="text"
              required
              maxLength={63}
              value={newHostname}
              onChange={(e) => setNewHostname(e.target.value)}
              placeholder="router-lab-01"
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm font-mono text-white focus:outline-none focus:border-cyan-500"
            />
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">Hãng (Vendor)</label>
            <select
              value={newVendor}
              onChange={(e) => setNewVendor(e.target.value)}
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-cyan-500"
            >
              <option value="cisco">Cisco</option>
              <option value="juniper">Juniper</option>
              <option value="huawei">Huawei</option>
              <option value="fortinet">Fortinet</option>
              <option value="linux">Linux</option>
              <option value="generic">Generic</option>
            </select>
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">IP cho phép (dấu phẩy)</label>
            <input
              type="text"
              value={newIps}
              onChange={(e) => setNewIps(e.target.value)}
              placeholder="10.10.1.1, 127.0.0.1"
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm font-mono text-white focus:outline-none focus:border-cyan-500"
            />
          </div>
          <div className="space-y-2">
            <div className="flex items-center gap-3 text-xs text-slate-300">
              {(['api', 'file', 'udp'] as const).map((ch) => (
                <label key={ch} className="inline-flex items-center gap-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={newChannels.includes(ch)}
                    onChange={() => toggleNewChannel(ch)}
                  />
                  <span className="uppercase">{ch}</span>
                </label>
              ))}
            </div>
            <button
              type="submit"
              disabled={creating || newChannels.length === 0}
              className="w-full px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-50 text-white text-xs font-semibold transition"
            >
              {creating ? 'Đang đăng ký...' : 'Xác nhận đăng ký'}
            </button>
          </div>
        </form>
      )}

      {/* Filter Bar */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1 bg-zinc-900 p-1 rounded-lg border border-white/10 text-xs">
            {(['all', 'active', 'disabled'] as const).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`px-3 py-1 rounded-md transition ${
                  statusFilter === st ? 'bg-cyan-600 text-white' : 'text-slate-400 hover:text-white'
                }`}
              >
                {st === 'all' ? 'Tất cả' : st === 'active' ? 'Hoạt động' : 'Vô hiệu hóa'}
              </button>
            ))}
          </div>

          <select
            value={channelFilter}
            onChange={(e) => setChannelFilter(e.target.value as ChannelFilter)}
            className="bg-zinc-900 border border-white/15 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
          >
            <option value="all">Tất cả kênh</option>
            <option value="udp">UDP Syslog</option>
            <option value="api">REST API</option>
            <option value="file">File Import</option>
          </select>
        </div>

        <div className="relative flex-1 md:max-w-sm">
          <Search className="w-4 h-4 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="search"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            placeholder="Tìm hostname, hãng, IP..."
            className="w-full bg-zinc-900 border border-white/15 rounded-lg pl-9 pr-3 py-1.5 text-sm text-slate-200 focus:outline-none focus:border-cyan-500"
          />
        </div>
      </div>

      {!isAdmin && (
        <div
          role="status"
          className="p-3 rounded-xl bg-amber-950/30 border border-amber-500/30 text-xs text-amber-200 flex items-center gap-2"
        >
          <ShieldAlert className="w-4 h-4 text-amber-400 shrink-0" />
          <span>
            Chế độ chỉ đọc — Tài khoản hiện tại chưa được cấp quyền quản trị để đăng ký, thay đổi
            trạng thái hoặc xoay token thiết bị.
          </span>
        </div>
      )}

      {error && (
        <ApiErrorBanner
          kind={error.kind}
          status={error.status}
          message={error.message}
          onRetry={() => void loadDevices()}
        />
      )}

      {/* Devices Table */}
      <div className="rounded-xl bg-[#141619] border border-white/10 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-900/90 text-slate-400 uppercase text-[11px] border-b border-white/10">
              <tr>
                <th className="px-4 py-3">Thiết bị</th>
                <th className="px-4 py-3">Hãng</th>
                <th className="px-4 py-3">Kênh</th>
                <th className="px-4 py-3">IP cho phép</th>
                <th className="px-4 py-3">Múi giờ / Đồng hồ</th>
                <th className="px-4 py-3">Trạng thái</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {loading && filteredDevices.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-400">
                    Đang tải danh sách thiết bị...
                  </td>
                </tr>
              ) : filteredDevices.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                    {error ? 'Không thể tải danh sách thiết bị từ API.' : devices.length === 0 ? 'API Lab chưa có thiết bị đăng ký.' : 'Không có thiết bị nào khớp bộ lọc.'}
                  </td>
                </tr>
              ) : (
                filteredDevices.map((dev) => {
                  const verified = isClockVerified(dev);
                  return (
                    <tr
                      key={dev.device_id}
                      onClick={() => setSelectedDevice(dev)}
                      className="hover:bg-white/[0.04] cursor-pointer transition"
                    >
                      <td className="px-4 py-3">
                        <div className="font-mono font-semibold text-white">{dev.hostname}</div>
                        <div className="text-[11px] font-mono text-slate-500">{dev.device_id}</div>
                      </td>
                      <td className="px-4 py-3 uppercase font-mono text-slate-300">{dev.vendor}</td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1">
                          {dev.channels.map((ch) => (
                            <span
                              key={ch}
                              className="px-2 py-0.5 rounded bg-zinc-800 text-cyan-300 font-mono text-[11px] uppercase"
                            >
                              {ch}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-4 py-3 font-mono text-slate-300">
                        {dev.allowed_ips.length ? dev.allowed_ips.join(', ') : '—'}
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-mono text-slate-300">
                          {dev.time_policy?.timezone_name ?? 'UTC'}
                        </div>
                        <div
                          className={`inline-flex items-center space-x-1 text-[11px] ${
                            verified ? 'text-emerald-400' : 'text-amber-400'
                          }`}
                        >
                          {verified ? (
                            <CheckCircle2 className="w-3 h-3" />
                          ) : (
                            <Clock className="w-3 h-3" />
                          )}
                          <span>{verified ? 'Đã xác minh' : 'Chưa xác minh'}</span>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                            dev.status === 'active'
                              ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30'
                              : 'bg-slate-700/50 text-slate-400 border-slate-600'
                          }`}
                        >
                          {dev.status}
                        </span>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Device Detail Drawer */}
      {selectedDevice && (
        <div
          className="fixed inset-0 z-50 bg-black/60 flex justify-end"
          onClick={() => setSelectedDevice(null)}
        >
          <aside
            className="w-full max-w-lg h-full bg-[#111316] border-l border-white/10 p-6 overflow-y-auto space-y-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="text-[11px] font-semibold uppercase tracking-wider text-cyan-400">
                  Chi tiết thiết bị
                </div>
                <h3 className="text-lg font-bold font-mono text-white">{selectedDevice.hostname}</h3>
                <p className="text-xs font-mono text-slate-500">{selectedDevice.device_id}</p>
              </div>
              <button
                type="button"
                onClick={() => setSelectedDevice(null)}
                className="p-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {isAdmin && (
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={drawerBusy}
                  onClick={() => handleToggleStatus(selectedDevice)}
                  className="px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/15 text-xs font-medium text-white transition"
                >
                  {selectedDevice.status === 'active' ? 'Vô hiệu hóa thiết bị' : 'Kích hoạt lại'}
                </button>
                <button
                  type="button"
                  disabled={drawerBusy}
                  onClick={() => handleRotateToken(selectedDevice)}
                  className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/30 text-xs font-medium text-amber-200 transition"
                >
                  <KeyRound className="w-3.5 h-3.5" />
                  <span>Xoay Token (Rotate)</span>
                </button>
              </div>
            )}

            <div className="p-4 rounded-xl bg-zinc-900/70 border border-white/10 space-y-2 text-xs">
              <div className="flex justify-between">
                <span className="text-slate-400">Trạng thái:</span>
                <span className="font-mono text-white">{selectedDevice.status}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Vendor:</span>
                <span className="font-mono uppercase text-white">{selectedDevice.vendor}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Token prefix:</span>
                <span className="font-mono text-cyan-300">
                  {selectedDevice.token_prefix ?? '—'}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">IP cho phép:</span>
                <span className="font-mono text-slate-200">
                  {selectedDevice.allowed_ips.join(', ') || '—'}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Kênh nạp:</span>
                <span className="font-mono uppercase text-slate-200">
                  {selectedDevice.channels.join(', ')}
                </span>
              </div>
            </div>

            <div className="p-4 rounded-xl bg-zinc-900/70 border border-white/10 space-y-2 text-xs">
              <div className="text-[11px] uppercase tracking-wider text-slate-400 font-semibold">
                Chính sách thời gian (Time Policy)
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Múi giờ:</span>
                <span className="font-mono text-white">
                  {selectedDevice.time_policy?.timezone_name ?? 'UTC'}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Xác minh đồng hồ:</span>
                <span className="font-mono text-white">
                  {isClockVerified(selectedDevice) ? 'Đã xác minh' : 'Chưa xác minh'}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-400">Hiệu lực đến:</span>
                <span className="font-mono text-slate-300">
                  {fmtTime(selectedDevice.time_policy?.verified_until)}
                </span>
              </div>
            </div>
          </aside>
        </div>
      )}
    </div>
  );
};

export default DeviceDetailPage;
