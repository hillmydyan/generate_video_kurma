import React, { useState, useEffect, useRef } from 'react';
import { Icon } from '@/components/ui/Icon';
import { useNotify } from '@/components/ui/NotificationProvider';
import { fmtDuration } from '@/lib/format';
import { api } from '@/lib/api';

type AdminTab = 'overview' | 'divisions' | 'health' | 'audit' | 'accounts' | 'users';

export const Admin: React.FC = () => {
  const { success, error, info, confirm, prompt } = useNotify();
  const [activeTab, setActiveTab] = useState<AdminTab>('overview');
  const [overview, setOverview] = useState<any>(null);
  const [divisions, setDivisions] = useState<any[]>([]);
  const [accounts, setAccounts] = useState<any[]>([]);
  const [users, setUsers] = useState<any[]>([]);
  const [resetCode, setResetCode] = useState<string>('');
  const [allModels, setAllModels] = useState<any[]>([]);
  const [syncingModels, setSyncingModels] = useState(false);

  const [selectedDiv, setSelectedDiv] = useState<any | null>(null);
  const isDivDirtyRef = useRef<boolean>(false);

  const [newAccId, setNewAccId] = useState('');
  const [newAccLabel, setNewAccLabel] = useState('');
  const [newAccKey, setNewAccKey] = useState('');
  const [newAccDiv, setNewAccDiv] = useState('kantor_a');

  const [newUsername, setNewUsername] = useState('');
  const [newName, setNewName] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newRole, setNewRole] = useState('DIVISION_MEMBER');
  const [newUserDiv, setNewUserDiv] = useState('kantor_a');

  const [editingUser, setEditingUser] = useState<any | null>(null);
  const [editName, setEditName] = useState('');
  const [editRole, setEditRole] = useState('DIVISION_MEMBER');
  const [editDiv, setEditDiv] = useState('kantor_a');
  const [editPassword, setEditPassword] = useState('');
  const [savingUser, setSavingUser] = useState(false);

  const fetchAdminData = async (forceRefreshSelected: boolean = false) => {
    try {
      const ov = await api.admin.getOverview();
      setOverview(ov);
      const divs = await api.admin.getDivisions();
      const divList = divs.divisions || [];
      setDivisions(divList);
      if (divList.length > 0) {
        setSelectedDiv((prev: any | null) => {
          if (!prev) return divList[0];
          if (forceRefreshSelected || !isDivDirtyRef.current) {
            return divList.find((d: any) => d.id === prev.id) || divList[0];
          }
          return prev;
        });
      }
      const accs = await api.admin.getAccounts();
      setAccounts(accs.accounts || []);
      const us = await api.admin.getUsers();
      setUsers(us.users || []);
      try {
        const rc = await api.admin.getResetCode();
        setResetCode(rc.code || '');
      } catch {}
      try {
        const mList = await api.admin.getModels();
        setAllModels(mList.models || []);
      } catch {
        const mList = await api.models.list();
        setAllModels(mList.models || []);
      }
    } catch (err) {
      console.error('Failed to load admin data', err);
    }
  };

  const handleSyncModels = async () => {
    if (syncingModels) return;
    setSyncingModels(true);
    try {
      const res = await api.admin.syncModels();
      if (res.models) setAllModels(res.models);
      success('Katalog Dimuat Ulang', 'Katalog model Azka Video & Image diperbarui.');
    } catch (err: any) {
      error('Gagal Sinkronisasi', err.message);
    } finally {
      setSyncingModels(false);
    }
  };

  useEffect(() => {
    fetchAdminData();
    const interval = setInterval(() => fetchAdminData(false), 15000);
    return () => clearInterval(interval);
  }, []);

  const handleSaveDivisionModels = async () => {
    if (!selectedDiv) return;
    try {
      await api.admin.updateDivisionModels(selectedDiv.id, {
        allowed_models: selectedDiv.allowed_models,
        default_video_model: selectedDiv.default_video_model,
        default_image_model: selectedDiv.default_image_model,
      });
      isDivDirtyRef.current = false;
      await fetchAdminData(true);
      success('Alokasi Model Diperbarui', `Pembatasan model untuk divisi ${selectedDiv.name} berhasil disimpan.`);
    } catch (err: any) {
      error('Gagal Menyimpan Divisi', err.message);
    }
  };

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.admin.createAccount({
        id: newAccId,
        label: newAccLabel,
        api_key: newAccKey,
        division_id: newAccDiv,
        slot: 'primary',
      });
      setNewAccId('');
      setNewAccLabel('');
      setNewAccKey('');
      fetchAdminData();
      success('Akun Azka Ditambahkan', `Akun ${newAccLabel} berhasil didaftarkan ke divisi ${newAccDiv}.`);
    } catch (err: any) {
      error('Gagal Menambahkan Akun', err.message);
    }
  };

  const handleTestKey = async (accId: string) => {
    try {
      const res = await api.admin.testAccountKey(accId);
      success('Status Key Azka', res.message || `Koneksi akun ${accId} aktif.`);
      fetchAdminData();
    } catch (err: any) {
      error('Uji Koneksi API Gagal', err.message);
      fetchAdminData();
    }
  };

  const handleChangeKey = async (accId: string) => {
    const newKey = await prompt({
      title: `Ganti Azka API Key (${accId})`,
      message: 'Masukkan API Key baru dari dashboard azka.video untuk akun ini.',
      placeholder: 'azk_...',
      confirmLabel: 'Simpan API Key',
      cancelLabel: 'Batal',
    });
    if (!newKey || !newKey.trim()) return;
    try {
      await api.admin.updateAccount(accId, { api_key: newKey.trim() });
      success('API Key Diperbarui', `API Key untuk akun ${accId} berhasil diganti dan dienkripsi.`);
      fetchAdminData();
    } catch (err: any) {
      error('Gagal Mengganti API Key', err.message);
    }
  };

  const handleMakePrimary = async (accId: string) => {
    try {
      await api.admin.makeAccountPrimary(accId);
      success('Slot Primer Diperbarui', `Akun ${accId} kini menjadi akun utama (Primary).`);
      fetchAdminData();
    } catch (err: any) {
      error('Gagal Mengubah Slot', err.message);
    }
  };

  const handleDeleteAccount = async (accId: string) => {
    const ok = await confirm({
      title: 'Hapus Akun Azka?',
      message: `Akun "${accId}" akan dihapus dari sistem.`,
      confirmLabel: 'Hapus Akun',
      cancelLabel: 'Batal',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.admin.deleteAccount(accId);
      fetchAdminData();
      success('Akun Dihapus', `Akun ${accId} telah dihapus dari sistem.`);
    } catch (err: any) {
      error('Gagal Menghapus Akun', err.message);
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.admin.createUser({
        username: newUsername,
        name: newName,
        password: newPassword,
        role: newRole,
        division_id: newUserDiv,
      });
      const addedUser = newUsername;
      setNewUsername('');
      setNewName('');
      setNewPassword('');
      fetchAdminData();
      success('User Baru Terdaftar', `Akun @${addedUser} berhasil ditambahkan ke divisi ${newUserDiv}.`);
    } catch (err: any) {
      error('Gagal Mendaftarkan User', err.message);
    }
  };

  const openEditUser = (u: any) => {
    setEditingUser(u);
    setEditName(u.name || '');
    setEditRole(u.role || 'DIVISION_MEMBER');
    setEditDiv(u.division_id || 'kantor_a');
    setEditPassword('');
  };

  const handleUpdateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingUser) return;
    setSavingUser(true);
    try {
      const payload: Record<string, any> = {
        name: editName.trim(),
        role: editRole,
        division_id: editDiv,
      };
      if (editPassword.trim()) {
        payload.password = editPassword.trim();
      }
      await api.admin.updateUser(editingUser.id, payload);
      const updatedId = editingUser.id;
      setEditingUser(null);
      setEditPassword('');
      fetchAdminData();
      success('User Diperbarui', `Data akun @${updatedId} berhasil disimpan.`);
    } catch (err: any) {
      error('Gagal Memperbarui User', err.message);
    } finally {
      setSavingUser(false);
    }
  };

  const handleDeleteUser = async (u: any) => {
    const ok = await confirm({
      title: 'Hapus Akun Anggota?',
      message: `Akun @${u.id} (${u.name}) akan dihapus dari sistem secara permanen.`,
      confirmLabel: 'Hapus User',
      cancelLabel: 'Batal',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.admin.deleteUser(u.id);
      if (editingUser?.id === u.id) setEditingUser(null);
      fetchAdminData();
      success('User Dihapus', `Akun @${u.id} berhasil dihapus dari sistem.`);
    } catch (err: any) {
      error('Gagal Menghapus User', err.message);
    }
  };

  const handleRotateResetCode = async () => {
    try {
      const res = await api.admin.rotateResetCode();
      setResetCode(res.code);
      info('Kode Reset Diputar', `Kode reset harian baru: ${res.code}`);
    } catch (err: any) {
      error('Gagal Memutar Kode Reset', err.message);
    }
  };

  return (
    <div className="flex-1 flex flex-col space-y-6">
      <div className="glass-card p-6 rounded-2xl flex flex-wrap items-center justify-between gap-4 border border-white/10">
        <div>
          <span className="kicker flex items-center gap-1.5">
            <span className="w-1.5 h-1.5 rounded-full bg-[#9cb080]" />
            <span>KONSOL SISTEM & DIVISI / ENGINE: azka.video</span>
          </span>
          <h1 className="text-2xl font-bold font-['Plus_Jakarta_Sans'] text-white mt-1">
            Admin Panel
          </h1>
          <p className="text-xs text-[#8f9286] mt-0.5">
            Manajemen API Key azka.video, kuota user, pembatasan model divisi, dan observabilitas sistem.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1 bg-[#111d22] p-1 rounded-full border border-white/5 text-xs font-medium">
          {(
            [
              ['overview', 'Overview'],
              ['divisions', 'Alokasi Divisi'],
              ['health', 'Kesehatan Engine'],
              ['audit', 'Audit Log'],
              ['accounts', 'Akun Azka'],
              ['users', 'Users'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setActiveTab(key)}
              className={`px-3 py-1.5 rounded-full transition ${
                activeTab === key ? 'bg-[#2b373c] text-white font-semibold' : 'text-[#8f9286] hover:text-white'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* TAB 1: OVERVIEW */}
      {activeTab === 'overview' && (
        <div className="space-y-6">
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="glass-card p-5 rounded-xl">
              <p className="kicker">PAKET & STATUS KEY</p>
              <p className="text-2xl font-bold font-mono text-[#10b981] mt-1">
                {overview?.active_accounts || 0} / {overview?.total_accounts || 0} Aktif
              </p>
              <p className="text-xs text-[#8f9286] mt-1 font-mono">Unlimited selama aktif</p>
            </div>
            <div className="glass-card p-5 rounded-xl">
              <p className="kicker">SUKSES HARI INI (AZKA)</p>
              <p className="text-2xl font-bold font-mono text-[#ffd28a] mt-1">
                {overview?.success_today || 0} Sukses
              </p>
              <p className="text-xs text-[#8f9286] mt-1 font-mono">
                {overview?.failed_today || 0} gagal hari ini
              </p>
            </div>
            <div className="glass-card p-5 rounded-xl">
              <p className="kicker">DIVISI & USER</p>
              <p className="text-2xl font-bold font-mono text-white mt-1">
                {overview?.divisions_count || 2} Divisi · {overview?.users_count || 0} User
              </p>
              <p className="text-xs text-[#8f9286] mt-1 font-mono">Anggota terdaftar</p>
            </div>
            <div className="glass-card p-5 rounded-xl">
              <p className="kicker">JOB IN-FLIGHT</p>
              <p className="text-2xl font-bold font-mono text-[#4f46e5] mt-1">
                {overview?.concurrency || 0} Task
              </p>
              <p className="text-xs text-[#8f9286] mt-1 font-mono">1 proses aktif/key</p>
            </div>
          </div>

          <div className="glass-panel p-6 rounded-2xl">
            <div className="flex items-center justify-between mb-4 border-b border-white/[0.08] pb-3">
              <h3 className="text-sm font-bold text-white">Health Metric Engine</h3>
              <span className="text-xs font-mono text-[#10b981] flex items-center gap-1.5">
                <span className="w-1.5 h-1.5 rounded-full bg-[#10b981]" />
                <span>azka.video API Connected</span>
              </span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {overview?.health_metric?.map((hm: any) => (
                <div key={hm.model_key} className="p-4 rounded-xl bg-[#111d22] border border-white/5 flex items-center justify-between">
                  <div>
                    <p className="text-xs font-bold text-white uppercase">{hm.label}</p>
                    <p className="text-[11px] text-[#8f9286] font-mono mt-0.5">
                      Median ≈ {fmtDuration(hm.median_sec)} · {hm.outputs_24h} output/24j
                    </p>
                  </div>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-[#10b981]/20 text-[#10b981]">
                    {hm.success_rate}%
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: ALOKASI DIVISI */}
      {activeTab === 'divisions' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-7 glass-panel p-6 rounded-2xl">
            <h3 className="text-sm font-bold text-white mb-4">Daftar Unit Divisi</h3>
            <div className="space-y-3">
              {divisions.map((d) => (
                <div
                  key={d.id}
                  onClick={() => {
                    setSelectedDiv(d);
                    isDivDirtyRef.current = false;
                  }}
                  className={`p-4 rounded-xl border cursor-pointer transition ${
                    selectedDiv?.id === d.id
                      ? 'bg-[#202c31] border-[#9cb080]'
                      : 'bg-[#111d22] border-white/5 hover:border-white/20'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="text-sm font-bold text-white">{d.name}</p>
                      <p className="text-xs text-[#8f9286] font-mono mt-0.5">ID: {d.id}</p>
                    </div>
                    <span className="text-xs font-mono text-[#ffd28a]">
                      {d.allowed_models?.length ? `${d.allowed_models.length} Model Diizinkan` : 'Semua Model'}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {selectedDiv && (
            <div className="lg:col-span-5 glass-panel p-6 rounded-2xl flex flex-col space-y-4">
              <div className="border-b border-white/[0.08] pb-3">
                <h3 className="text-sm font-bold text-white">Pengaturan Divisi: {selectedDiv.name}</h3>
                <p className="text-xs text-[#8f9286] font-mono mt-0.5">ID: {selectedDiv.id}</p>
              </div>

              <div>
                <div className="flex items-center justify-between gap-2 mb-2">
                  <div>
                    <label className="kicker block">MODEL YANG DIIZINKAN</label>
                    <p className="text-[10px] text-[#8f9286] font-mono mt-0.5">
                      Sumber: Katalog azka.video
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={handleSyncModels}
                    disabled={syncingModels}
                    className="px-2.5 py-1 rounded-lg bg-[#111d22] hover:bg-white/10 border border-white/10 text-[11px] font-semibold text-[#9cb080] flex items-center gap-1.5 disabled:opacity-50 cursor-pointer"
                  >
                    <Icon name="sync" size={13} className={syncingModels ? 'animate-spin' : ''} />
                    <span>Reload</span>
                  </button>
                </div>
                <div className="space-y-2 max-h-56 overflow-y-auto p-1">
                  {allModels.map((m) => {
                    const isChecked = selectedDiv.allowed_models?.includes(m.key);
                    return (
                      <label
                        key={m.key}
                        className="flex items-center gap-2.5 p-2 rounded-lg bg-[#111d22] text-xs cursor-pointer hover:bg-white/5"
                      >
                        <input
                          type="checkbox"
                          checked={Boolean(isChecked)}
                          onChange={(e) => {
                            const cur = selectedDiv.allowed_models || [];
                            const next = e.target.checked
                              ? [...cur, m.key]
                              : cur.filter((k: string) => k !== m.key);
                            setSelectedDiv({ ...selectedDiv, allowed_models: next });
                            isDivDirtyRef.current = true;
                          }}
                          className="accent-[#9cb080]"
                        />
                        <span className="font-semibold text-white">{m.label}</span>
                        <span className="px-1.5 py-0.5 rounded bg-white/5 text-[9px] font-mono uppercase text-[#8f9286]">
                          {m.type === 'image' ? 'IMG' : 'VID'}
                        </span>
                        <span className="text-[#10b981] ml-auto font-mono">Unlimited</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <div>
                  <label className="kicker block mb-1">DEFAULT VIDEO</label>
                  <select
                    value={selectedDiv.default_video_model || ''}
                    onChange={(e) => {
                      setSelectedDiv({ ...selectedDiv, default_video_model: e.target.value || null });
                      isDivDirtyRef.current = true;
                    }}
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#111d22] border border-white/10 text-xs text-white"
                  >
                    <option value="">Default Global</option>
                    {allModels
                      .filter((m) => m.type === 'video')
                      .map((m) => (
                        <option key={m.key} value={m.key}>{m.label}</option>
                      ))}
                  </select>
                </div>
                <div>
                  <label className="kicker block mb-1">DEFAULT GAMBAR</label>
                  <select
                    value={selectedDiv.default_image_model || ''}
                    onChange={(e) => {
                      setSelectedDiv({ ...selectedDiv, default_image_model: e.target.value || null });
                      isDivDirtyRef.current = true;
                    }}
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#111d22] border border-white/10 text-xs text-white"
                  >
                    <option value="">Default Global</option>
                    {allModels
                      .filter((m) => m.type === 'image')
                      .map((m) => (
                        <option key={m.key} value={m.key}>{m.label}</option>
                      ))}
                  </select>
                </div>
              </div>

              <button
                type="button"
                onClick={handleSaveDivisionModels}
                className="btn btn-primary py-2 text-xs font-bold rounded-lg mt-2"
              >
                Simpan Pembatasan Model
              </button>
            </div>
          )}
        </div>
      )}

      {/* TAB 5: AKUN AZKA */}
      {activeTab === 'accounts' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-8 space-y-4">
            <h3 className="text-sm font-bold text-white">Akun API azka.video Terpasang</h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {accounts.map((acc) => (
                <div key={acc.id} className="glass-card p-5 rounded-xl border border-white/10 space-y-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="text-sm font-bold text-white">{acc.label}</p>
                      <span className="text-[10px] font-mono text-[#8f9286] uppercase">Slot: {acc.slot || 'primary'}</span>
                    </div>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold capitalize ${
                        acc.status === 'active' && acc.package_active !== false
                          ? 'bg-[#10b981]/20 text-[#10b981]'
                          : 'bg-[#fb7185]/20 text-[#fb7185]'
                      }`}
                    >
                      {acc.package_active === false ? 'Paket Habis' : acc.is_busy ? 'Sibuk' : 'Siap'}
                    </span>
                  </div>
                  <p className="text-xs font-mono text-[#8f9286]">Key: {acc.key_masked}</p>
                  <div className="flex items-center justify-between text-xs font-mono pt-2 border-t border-white/5">
                    <span>Divisi: <strong className="text-white">{acc.division_id}</strong></span>
                    <span className="text-[#ffd28a]">
                      Hari ini: {acc.success_today || 0} ✓ / {acc.failed_today || 0} ✕
                    </span>
                  </div>
                  <div className="flex items-center justify-between pt-2 border-t border-white/5 gap-1.5">
                    <button
                      type="button"
                      onClick={() => handleTestKey(acc.id)}
                      className="btn btn-ghost py-1 px-2.5 text-[11px] rounded"
                    >
                      Cek Status
                    </button>
                    <button
                      type="button"
                      onClick={() => handleChangeKey(acc.id)}
                      className="btn btn-ghost py-1 px-2.5 text-[11px] rounded text-[#9cb080]"
                    >
                      Ganti Key
                    </button>
                    {acc.slot !== 'primary' && (
                      <button
                        type="button"
                        onClick={() => handleMakePrimary(acc.id)}
                        className="btn btn-ghost py-1 px-2 text-[10px] rounded"
                      >
                        Set Primer
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => handleDeleteAccount(acc.id)}
                      className="text-[#fb7185] hover:text-red-400 p-1 ml-auto"
                      title="Hapus Akun"
                    >
                      <Icon name="delete" size={16} />
                    </button>
                  </div>
                </div>
              ))}
            </div>

            <form onSubmit={handleCreateAccount} className="glass-panel p-5 rounded-xl space-y-3 mt-6">
              <h4 className="text-xs font-bold text-white kicker">+ TAMBAH API KEY AZKA.VIDEO</h4>
              <div className="grid grid-cols-2 gap-3">
                <input
                  type="text"
                  required
                  placeholder="ID Akun (e.g. azka_kantor_a)"
                  value={newAccId}
                  onChange={(e) => setNewAccId(e.target.value)}
                  className="glass-input text-xs"
                />
                <input
                  type="text"
                  required
                  placeholder="Label Akun (e.g. Key Primer Kantor A)"
                  value={newAccLabel}
                  onChange={(e) => setNewAccLabel(e.target.value)}
                  className="glass-input text-xs"
                />
              </div>
              <input
                type="password"
                required
                placeholder="Azka API Key (azk_...)"
                value={newAccKey}
                onChange={(e) => setNewAccKey(e.target.value)}
                className="w-full glass-input text-xs font-mono"
              />
              <div className="flex items-center justify-between">
                <select
                  value={newAccDiv}
                  onChange={(e) => setNewAccDiv(e.target.value)}
                  className="glass-input text-xs font-mono"
                >
                  {divisions.length > 0 ? (
                    divisions.map((d) => (
                      <option key={d.id} value={d.id}>{d.name}</option>
                    ))
                  ) : (
                    <>
                      <option value="kantor_a">Kantor A</option>
                      <option value="kantor_b">Kantor B</option>
                    </>
                  )}
                </select>
                <button type="submit" className="btn btn-indigo py-1.5 px-4 text-xs font-bold rounded-lg">
                  Simpan Akun
                </button>
              </div>
            </form>
          </div>

          <div className="lg:col-span-4 glass-panel p-6 rounded-2xl flex flex-col space-y-4">
            <h3 className="text-sm font-bold text-white">Kode Reset Password Harian</h3>
            <p className="text-xs text-[#8f9286]">
              Kode ini diberikan kepada anggota yang lupa password untuk mereset password mereka.
            </p>
            <div className="p-4 rounded-xl bg-[#111d22] border border-white/10 text-center font-mono text-xl font-bold tracking-widest text-[#9cb080]">
              {resetCode || 'MEMUAT...'}
            </div>
            <button
              onClick={handleRotateResetCode}
              className="btn btn-ghost py-2 text-xs font-mono rounded-lg flex items-center justify-center gap-2"
            >
              <Icon name="refresh" size={16} />
              <span>Putar Kode Baru</span>
            </button>
          </div>
        </div>
      )}

      {/* TAB 6: USERS */}
      {activeTab === 'users' && (
        <div className="space-y-6">
          <div className="glass-panel p-6 rounded-2xl">
            <h3 className="text-sm font-bold text-white mb-4">Anggota Terdaftar</h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-white/[0.08] text-[#8f9286] font-mono kicker">
                    <th className="py-2.5 px-3">USERNAME</th>
                    <th className="py-2.5 px-3">NAMA</th>
                    <th className="py-2.5 px-3">ROLE</th>
                    <th className="py-2.5 px-3">DIVISI</th>
                    <th className="py-2.5 px-3 text-right">AKSI</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04]">
                  {users.map((u) => (
                    <tr key={u.id} className="hover:bg-white/[0.02]">
                      <td className="py-3 px-3 font-mono text-[#9cb080] font-semibold">{u.id}</td>
                      <td className="py-3 px-3 font-medium text-white">{u.name}</td>
                      <td className="py-3 px-3 font-mono">{u.role}</td>
                      <td className="py-3 px-3 font-mono uppercase">{u.division_id}</td>
                      <td className="py-3 px-3 text-right">
                        <div className="inline-flex items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => openEditUser(u)}
                            className="btn btn-ghost py-1 px-2.5 text-[11px] rounded-lg flex items-center gap-1 text-[#9cb080] hover:text-white border border-white/5 hover:border-white/15"
                          >
                            <Icon name="visibility" size={14} />
                            <span>Edit</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDeleteUser(u)}
                            className="btn btn-ghost py-1 px-2.5 text-[11px] rounded-lg flex items-center gap-1 text-[#fb7185] hover:text-red-400 border border-white/5 hover:border-red-500/30"
                          >
                            <Icon name="delete" size={14} />
                            <span>Hapus</span>
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {editingUser && (
            <div
              className="fixed inset-0 z-50 bg-black/75 backdrop-blur-md flex items-center justify-center p-4"
              onClick={() => setEditingUser(null)}
            >
              <form
                onSubmit={handleUpdateUser}
                onClick={(e) => e.stopPropagation()}
                className="glass-panel w-full max-w-md rounded-2xl p-6 border border-white/15 shadow-2xl space-y-4"
              >
                <div className="flex items-center justify-between border-b border-white/10 pb-3">
                  <div>
                    <span className="kicker text-[10px]">EDIT ANGGOTA</span>
                    <h4 className="text-sm font-bold text-white font-mono mt-0.5">@{editingUser.id}</h4>
                  </div>
                  <button
                    type="button"
                    onClick={() => setEditingUser(null)}
                    className="w-7 h-7 rounded-lg bg-white/5 hover:bg-white/10 flex items-center justify-center text-zinc-400 hover:text-white"
                  >
                    <Icon name="close" size={16} />
                  </button>
                </div>

                <div>
                  <label className="kicker block mb-1.5">NAMA LENGKAP</label>
                  <input
                    type="text"
                    required
                    value={editName}
                    onChange={(e) => setEditName(e.target.value)}
                    className="w-full glass-input text-xs"
                  />
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="kicker block mb-1.5">ROLE</label>
                    <select
                      value={editRole}
                      onChange={(e) => setEditRole(e.target.value)}
                      className="w-full glass-input text-xs font-mono"
                    >
                      <option value="DIVISION_MEMBER">DIVISION_MEMBER</option>
                      <option value="DIVISION_ADMIN">DIVISION_ADMIN</option>
                      <option value="SUPER_ADMIN">SUPER_ADMIN</option>
                    </select>
                  </div>
                  <div>
                    <label className="kicker block mb-1.5">DIVISI</label>
                    <select
                      value={editDiv}
                      onChange={(e) => setEditDiv(e.target.value)}
                      className="w-full glass-input text-xs font-mono"
                    >
                      {divisions.length > 0 ? (
                        divisions.map((d) => (
                          <option key={d.id} value={d.id}>{d.name} ({d.id})</option>
                        ))
                      ) : (
                        <>
                          <option value="kantor_a">Kantor A</option>
                          <option value="kantor_b">Kantor B</option>
                        </>
                      )}
                    </select>
                  </div>
                </div>

                <div>
                  <label className="kicker block mb-1.5">PASSWORD BARU (OPSIONAL)</label>
                  <input
                    type="password"
                    value={editPassword}
                    onChange={(e) => setEditPassword(e.target.value)}
                    placeholder="Kosongkan jika tidak ingin mengganti password"
                    className="w-full glass-input text-xs"
                  />
                </div>

                <div className="flex items-center justify-end gap-2 pt-2 border-t border-white/10">
                  <button
                    type="button"
                    onClick={() => setEditingUser(null)}
                    className="btn btn-ghost py-2 px-4 text-xs rounded-lg"
                  >
                    Batal
                  </button>
                  <button
                    type="submit"
                    disabled={savingUser}
                    className="btn btn-primary py-2 px-5 text-xs font-bold rounded-lg flex items-center gap-1.5"
                  >
                    {savingUser && <Icon name="sync" size={14} className="animate-fs-spin" />}
                    <span>Simpan Perubahan</span>
                  </button>
                </div>
              </form>
            </div>
          )}

          <form onSubmit={handleCreateUser} className="glass-panel p-6 rounded-2xl space-y-4">
            <h4 className="text-xs font-bold kicker">+ DAFTARKAN USER BARU</h4>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <input
                type="text"
                required
                placeholder="Username (e.g. rina_a)"
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
                className="glass-input text-xs font-mono"
              />
              <input
                type="text"
                required
                placeholder="Nama Lengkap"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                className="glass-input text-xs"
              />
              <input
                type="password"
                required
                placeholder="Password (min 6 karakter)"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="glass-input text-xs"
              />
            </div>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <select
                  value={newRole}
                  onChange={(e) => setNewRole(e.target.value)}
                  className="glass-input text-xs font-mono"
                >
                  <option value="DIVISION_MEMBER">DIVISION_MEMBER</option>
                  <option value="DIVISION_ADMIN">DIVISION_ADMIN</option>
                  <option value="SUPER_ADMIN">SUPER_ADMIN</option>
                </select>
                <select
                  value={newUserDiv}
                  onChange={(e) => setNewUserDiv(e.target.value)}
                  className="glass-input text-xs font-mono"
                >
                  {divisions.length > 0 ? (
                    divisions.map((d) => (
                      <option key={d.id} value={d.id}>{d.name}</option>
                    ))
                  ) : (
                    <>
                      <option value="kantor_a">Kantor A</option>
                      <option value="kantor_b">Kantor B</option>
                    </>
                  )}
                </select>
              </div>
              <button type="submit" className="btn btn-primary py-2 px-6 text-xs font-bold rounded-lg">
                Daftarkan User
              </button>
            </div>
          </form>
        </div>
      )}

      {(activeTab === 'health' || activeTab === 'audit') && (
        <div className="glass-panel p-12 text-center rounded-2xl text-[#8f9286]">
          <Icon name="terminal" size={40} className="opacity-40 mb-2" />
          <p className="text-sm font-semibold text-white">Live Telemetry & Logs</p>
          <p className="text-xs font-mono mt-1">Worker Azka Video aktif (1 proses per API Key · WIB)</p>
        </div>
      )}
    </div>
  );
};
