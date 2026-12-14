import React, { useState, useEffect, useRef } from 'react';
import { Icon } from '@/components/ui/Icon';
import { useNotify } from '@/components/ui/NotificationProvider';
import { useEventsCtx } from '@/lib/useEvents';
import { fmtDuration, fmtTime } from '@/lib/format';
import { api, withAuthUrl } from '@/lib/api';

function humanizeError(raw?: string): string {
  if (!raw) {
    return 'Permintaan belum dapat diselesaikan oleh server azka.video. Silakan coba kembali.';
  }
  const lower = raw.toLowerCase();
  if (lower.includes('timeout') || lower.includes('aborted')) {
    return 'Waktu koneksi ke server habis. Silakan periksa jaringan lalu coba lagi.';
  }
  if (lower.includes('429') || lower.includes('sibuk') || lower.includes('proses berjalan')) {
    return 'API Key azka.video sedang dipakai proses lain (Web Studio / antrean). Silakan coba lagi sebentar lagi.';
  }
  if (lower.includes('quota') || lower.includes('kuota')) {
    return 'Kuota harian pembuatan Anda sudah mencapai batas.';
  }
  return raw;
}

function formatOfficeName(divisionId?: string): string {
  if (!divisionId) return 'Kantor A';
  return divisionId
    .split('_')
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
    .join(' ');
}

interface RefItem {
  path: string;
  name: string;
}

export const Studio: React.FC = () => {
  const { lastTaskUpdate } = useEventsCtx();
  const { success, error, info, warning } = useNotify();

  const [models, setModels] = useState<any[]>([]);
  const [selectedModelKey, setSelectedModelKey] = useState<string>('azka_video');
  const [selectedAspect, setSelectedAspect] = useState<string>('9:16');
  const [selectedDuration, setSelectedDuration] = useState<number>(5);
  const [selectedMode, setSelectedMode] = useState<string>('auto');
  const [prompt, setPrompt] = useState('');
  const [references, setReferences] = useState<RefItem[]>([]);
  const [isListening, setIsListening] = useState(false);

  const [tasks, setTasks] = useState<any[]>([]);
  const [activeTask, setActiveTask] = useState<any | null>(null);
  const [quota, setQuota] = useState<any>(null);
  const [hasActiveKey, setHasActiveKey] = useState<boolean | null>(null);
  const [loading, setLoading] = useState(false);
  const [uploadingRef, setUploadingRef] = useState(false);
  const [user, setUser] = useState<any>(null);

  const [modelPopupOpen, setModelPopupOpen] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const raw = localStorage.getItem('snapgen_user');
    if (raw) {
      try {
        setUser(JSON.parse(raw));
      } catch {}
    }
  }, []);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.max(128, el.scrollHeight)}px`;
  }, [prompt]);

  useEffect(() => {
    api.models
      .list()
      .then((res) => {
        const list = res.models || [];
        setModels(list);
        if (list.length > 0) {
          const defKey = res.default_video_model || list[0].key;
          const found = list.find((m: any) => m.key === defKey) || list[0];
          setSelectedModelKey(found.key);
          if (found.options?.aspect?.length) setSelectedAspect(found.options.aspect[0]);
          if (found.options?.duration?.length) setSelectedDuration(found.options.duration[0]);
        }
      })
      .catch((err) => {
        error('Gagal Memuat Model', err.message);
      });

    const reuse = sessionStorage.getItem('snapgen_reuse');
    if (reuse) {
      try {
        const parsed = JSON.parse(reuse);
        if (parsed.prompt) setPrompt(parsed.prompt);
        if (parsed.model_key) setSelectedModelKey(parsed.model_key);
        if (parsed.options?.aspect) setSelectedAspect(parsed.options.aspect);
        if (parsed.options?.duration) setSelectedDuration(parsed.options.duration);
        if (parsed.options?.mode) setSelectedMode(parsed.options.mode);
        if (Array.isArray(parsed.references)) {
          setReferences(parsed.references.map((p: string, i: number) => ({ path: p, name: `Ref #${i + 1}` })));
        }
      } catch {}
      sessionStorage.removeItem('snapgen_reuse');
    }
  }, []);

  const loadTasksAndQuota = async () => {
    if (!user) return;
    try {
      const [qRes, tRes, cRes] = await Promise.allSettled([
        api.tasks.getQuota(user.id),
        api.tasks.list({ limit: 24 }),
        api.admin.getCredits(0),
      ]);

      if (qRes.status === 'fulfilled') {
        setQuota(qRes.value);
      }
      if (cRes.status === 'fulfilled' && cRes.value?.accounts) {
        const userDiv = user?.division_id || 'kantor_a';
        const divAccs = cRes.value.accounts.filter((a: any) => a.division_id === userDiv);
        const active = divAccs.some((a: any) => a.status === 'active' && a.package_active !== false);
        setHasActiveKey(active);
      }
      if (tRes.status === 'fulfilled') {
        const fetched = tRes.value.tasks || [];
        setTasks(fetched);
        if (fetched.length > 0) {
          setActiveTask((prev: any) => {
            if (!prev) return fetched[0];
            const updated = fetched.find((item: any) => item.task_id === prev.task_id);
            return updated ? { ...prev, ...updated } : prev;
          });
        }
      }
    } catch {}
  };

  useEffect(() => {
    loadTasksAndQuota();
  }, [user]);

  useEffect(() => {
    if (!user) return;
    const hasPending =
      tasks.some((t) => ['queued', 'generating', 'downloading'].includes(t.status)) ||
      (activeTask && ['queued', 'generating', 'downloading'].includes(activeTask.status));

    if (!hasPending) return;
    const timer = setInterval(() => {
      loadTasksAndQuota();
    }, 4000);
    return () => clearInterval(timer);
  }, [tasks, activeTask, user]);

  useEffect(() => {
    if (lastTaskUpdate) {
      setTasks((prev) => {
        const idx = prev.findIndex((t) => t.task_id === lastTaskUpdate.task_id);
        if (idx >= 0) {
          const next = [...prev];
          next[idx] = { ...next[idx], ...lastTaskUpdate };
          return next;
        }
        return [lastTaskUpdate, ...prev].slice(0, 24);
      });
      if (activeTask && activeTask.task_id === lastTaskUpdate.task_id) {
        setActiveTask((prev: any) => ({ ...prev, ...lastTaskUpdate }));
      }
    }
  }, [lastTaskUpdate]);

  const currentModel = models.find((m) => m.key === selectedModelKey) || models[0];
  const isImageModel = currentModel?.type === 'image';
  const maxReferences = isImageModel ? 5 : selectedMode === 'i2v' ? 1 : selectedMode === 't2v' ? 0 : 7;
  const maxPromptChars = isImageModel ? 4000 : 10000;
  const isModelLocked = models.length === 1;
  const remainingQuota = quota?.remaining ?? 35;

  const effectiveTask = activeTask;
  const isProcessing =
    loading ||
    Boolean(effectiveTask && ['queued', 'generating', 'downloading'].includes(effectiveTask.status));

  const trimmedLen = prompt.trim().length;
  const isPromptEmpty = trimmedLen === 0;
  const isPromptTooShort = trimmedLen > 0 && trimmedLen < 3;
  const isPromptTooLong = trimmedLen > maxPromptChars;
  const isQuotaDepleted = remainingQuota <= 0;
  const isKeyMissing = hasActiveKey === false;
  const isModeRefMismatch =
    !isImageModel &&
    ((selectedMode === 'i2v' && references.length !== 1) ||
      (selectedMode === 'r2v' && references.length < 1));

  const isGenerateDisabled =
    isProcessing ||
    isPromptEmpty ||
    isPromptTooShort ||
    isPromptTooLong ||
    isQuotaDepleted ||
    isKeyMissing ||
    isModeRefMismatch;

  const generateTooltip = isProcessing
    ? 'Sedang memproses permintaan saat ini'
    : isKeyMissing
    ? 'Belum ada API Key azka.video aktif untuk kantor ini'
    : isPromptEmpty
    ? 'Tulis deskripsi prompt terlebih dahulu'
    : isPromptTooShort
    ? 'Prompt minimal 3 karakter'
    : isPromptTooLong
    ? `Prompt maksimal ${maxPromptChars.toLocaleString('id-ID')} karakter`
    : isQuotaDepleted
    ? 'Kuota harian Anda sudah habis'
    : isModeRefMismatch
    ? selectedMode === 'i2v'
      ? 'Mode I2V membutuhkan tepat 1 foto acuan'
      : 'Mode R2V membutuhkan 1–7 foto acuan'
    : 'Generate sekarang (Ctrl + Enter)';

  const detectedAutoMode =
    references.length === 0 ? 'T2V' : references.length === 1 ? 'I2V' : 'R2V';

  const handleGenerate = async () => {
    if (isGenerateDisabled || !user || !currentModel) return;
    setLoading(true);

    try {
      const refPaths = isImageModel
        ? references.slice(0, 5).map((r) => r.path)
        : selectedMode === 't2v'
        ? []
        : references.slice(0, 7).map((r) => r.path);

      const payload = {
        model_key: selectedModelKey,
        media_type: currentModel.type,
        options: {
          aspect: selectedAspect,
          ...(currentModel.type === 'video'
            ? { duration: selectedDuration, mode: selectedMode }
            : {}),
        },
        entries: [
          {
            prompt: prompt.trim(),
            count: 1,
            image_path: refPaths[0] || undefined,
            references: refPaths,
          },
        ],
        image_mode: refPaths.length > 1 ? 'multi_ref' : refPaths.length === 1 ? 'per_entry' : 'none',
      };

      const res = await api.tasks.generate(user.id, payload);
      if (res.tasks && res.tasks.length > 0) {
        const newTask = res.tasks[0];
        setTasks((prev) => [newTask, ...prev].slice(0, 24));
        setActiveTask(newTask);
      }

      const estFinish = fmtTime(new Date(Date.now() + (res.estimate?.total_sec || 45) * 1000));
      success(
        'Tugas Masuk Antrean Azka',
        `${currentModel.label} · Estimasi selesai sekitar pukul ${estFinish} WIB`
      );
      loadTasksAndQuota();
      setTimeout(() => window.dispatchEvent(new Event('snapgen_credits_refresh')), 2000);
    } catch (err: any) {
      error('Gagal Mengirim Tugas', humanizeError(err.message));
    } finally {
      setLoading(false);
    }
  };

  const handleCancelTask = async () => {
    if (!effectiveTask) return;
    try {
      await api.tasks.delete(effectiveTask.task_id);
      const remaining = tasks.filter((t) => t.task_id !== effectiveTask.task_id);
      setTasks(remaining);
      setActiveTask(remaining[0] || null);
      info('Tugas Dibatalkan', 'Tugas dibatalkan dan kuota harian dikembalikan.');
      loadTasksAndQuota();
    } catch {
      setActiveTask(null);
    }
  };

  const handleRetryTask = () => {
    if (!effectiveTask) return;
    if (effectiveTask.prompt) setPrompt(effectiveTask.prompt);
    textareaRef.current?.focus();
    info('Siap Mencoba Lagi', 'Prompt telah dimuat kembali ke kolom kontrol.');
  };

  const handleUseAsReference = () => {
    if (!effectiveTask?.result_url || effectiveTask.media_type !== 'image') return;
    if (references.length >= maxReferences && maxReferences > 0) {
      warning('Batas Foto Acuan Tercapai', `Maksimal ${maxReferences} foto acuan.`);
      return;
    }
    const cleanPath = effectiveTask.result_url.replace(/^\//, '');
    setReferences((prev) => [
      ...prev,
      { path: cleanPath, name: `Hasil #${effectiveTask.task_id.slice(-6)}` },
    ]);
    if (!isImageModel && selectedMode === 't2v') {
      setSelectedMode('auto');
    }
    info('Ditambahkan ke Referensi', 'Gambar hasil telah ditambahkan ke daftar foto acuan.');
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      handleGenerate();
    }
  };

  const handleUploadImages = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    if (files.length === 0) return;

    const allowedLimit = isImageModel ? 5 : 7;
    const slotsLeft = allowedLimit - references.length;
    if (slotsLeft <= 0) {
      warning('Batas Foto Acuan Tercapai', `Maksimal ${allowedLimit} foto acuan.`);
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }

    setUploadingRef(true);
    try {
      const toUpload = files.slice(0, slotsLeft);
      const added: RefItem[] = [];
      for (const file of toUpload) {
        if (file.size > 3.5 * 1024 * 1024) {
          error('File Terlalu Besar', `${file.name} melebihi batas maksimal 3,5 MB (aturan azka.video).`);
          continue;
        }
        const res = await api.tasks.upload(file);
        added.push({ path: res.path, name: res.filename || file.name });
      }
      if (added.length > 0) {
        setReferences((prev) => [...prev, ...added]);
        if (!isImageModel && selectedMode === 't2v') {
          setSelectedMode('auto');
        }
        info('Foto Acuan Terpasang', `${added.length} foto berhasil diunggah.`);
      }
    } catch (err: any) {
      error('Gagal Mengunggah Gambar', humanizeError(err.message));
    } finally {
      setUploadingRef(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleVoiceDictation = () => {
    const SpeechRecognition =
      (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SpeechRecognition) {
      warning('Dikte Suara Tidak Didukung', 'Browser Anda belum mendukung Web Speech API.');
      return;
    }
    try {
      const recognition = new SpeechRecognition();
      recognition.lang = 'id-ID';
      recognition.interimResults = false;
      recognition.onstart = () => setIsListening(true);
      recognition.onend = () => setIsListening(false);
      recognition.onerror = () => setIsListening(false);
      recognition.onresult = (event: any) => {
        const transcript = event.results[0]?.[0]?.transcript;
        if (transcript) {
          setPrompt((prev) => (prev.trim() ? `${prev.trim()} ${transcript}` : transcript));
        }
      };
      recognition.start();
    } catch {
      setIsListening(false);
    }
  };

  const statusLabel = !effectiveTask
    ? 'Menunggu prompt'
    : effectiveTask.status === 'completed'
    ? 'Selesai dibuat'
    : effectiveTask.status === 'failed'
    ? `Gagal membuat ${effectiveTask.media_type === 'image' ? 'gambar' : 'video'}`
    : effectiveTask.status === 'queued'
    ? 'Dalam antrean kantor…'
    : `Sedang memproses (${effectiveTask.provider_pct || 12}%)…`;

  const statusDotColor = !effectiveTask
    ? 'bg-slate-400'
    : effectiveTask.status === 'completed'
    ? 'bg-[#10b981]'
    : effectiveTask.status === 'failed'
    ? 'bg-[#fb7185]'
    : 'bg-[#f59e0b] animate-pulse';

  const previewAspect = effectiveTask?.options?.aspect || selectedAspect || '9:16';

  return (
    <div className="flex-1 w-full max-w-[1280px] mx-auto">
      <input
        type="file"
        multiple
        ref={fileInputRef}
        onChange={handleUploadImages}
        accept="image/png,image/jpeg,image/webp"
        className="hidden"
        aria-label="Unggah foto acuan"
      />

      <div className="flex flex-col-reverse lg:flex-row items-stretch lg:items-start gap-6 pb-4">
        {/* KOLOM KIRI: PANEL KONTROL */}
        <section
          aria-label="Panel Kontrol Azka Studio"
          className="w-full lg:w-[420px] shrink-0 rounded-[12px] bg-[#0c151a] border border-white/15 p-4 flex flex-col gap-4 shadow-xl"
        >
          {/* a. Textarea Prompt */}
          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <label
                htmlFor="studio-prompt-input"
                className="font-mono uppercase text-[11px] font-semibold tracking-wider text-[#cbd5e1]"
              >
                {isImageModel ? 'PROMPT GAMBAR' : 'PROMPT VIDEO'}
              </label>
              <span
                className={`text-xs ${isPromptTooLong ? 'text-rose-400 font-semibold' : 'text-[#cbd5e1]'}`}
                aria-live="polite"
              >
                {prompt.length.toLocaleString('id-ID')} / {maxPromptChars.toLocaleString('id-ID')}
              </span>
            </div>

            <div className="rounded-[8px] bg-[#070d10] border border-white/15 focus-within:border-[#9cb080] focus-within:ring-2 focus-within:ring-[#9cb080]/40 transition flex flex-col">
              <textarea
                id="studio-prompt-input"
                ref={textareaRef}
                rows={5}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={
                  isImageModel
                    ? 'Contoh: Foto produk kopi susu estetik di meja kayu dengan cahaya pagi lembut...'
                    : 'Contoh: Video sinematik ombak pantai saat matahari terbenam, kamera bergerak perlahan...'
                }
                className="w-full bg-transparent border-0 outline-none p-3 text-sm text-[#f1f5f9] placeholder-[#94a3b8] leading-relaxed resize-none min-h-[128px]"
              />

              <div className="flex items-center justify-between gap-2 px-2.5 py-2 border-t border-white/10 bg-[#0a1216] rounded-b-[8px]">
                <button
                  type="button"
                  onClick={() => {
                    if (prompt.trim()) {
                      setPrompt(
                        (prev) =>
                          `${prev.trim()}, pencahayaan sinematik detail tinggi, kualitas kamera profesional, komposisi visual tajam`
                      );
                    } else {
                      warning('Prompt Masih Kosong', 'Tulis ide singkat terlebih dahulu sebelum memperkaya prompt.');
                    }
                  }}
                  className="px-2.5 py-1.5 rounded-[8px] border border-white/15 bg-white/[0.03] hover:bg-white/10 text-xs font-medium text-[#e2e8f0] flex items-center gap-1.5 transition"
                >
                  <Icon name="sparkles" size={14} className="text-[#ffd28a]" />
                  <span>Perkaya Prompt</span>
                </button>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={handleVoiceDictation}
                    title="Dikte suara (Bahasa Indonesia)"
                    className={`w-8 h-8 rounded-[8px] border flex items-center justify-center transition ${
                      isListening
                        ? 'bg-rose-500/20 border-rose-400 text-rose-300 animate-pulse'
                        : 'border-white/15 bg-white/[0.03] hover:bg-white/10 text-[#cbd5e1] hover:text-white'
                    }`}
                  >
                    <Icon name={isListening ? 'mic' : 'mic_none'} size={15} />
                  </button>

                  <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    disabled={uploadingRef || (!isImageModel && selectedMode === 't2v')}
                    title="Lampirkan foto acuan (maks 3,5 MB/foto)"
                    className="w-8 h-8 rounded-[8px] border border-white/15 bg-white/[0.03] hover:bg-white/10 disabled:opacity-40 text-[#cbd5e1] hover:text-white flex items-center justify-center transition"
                  >
                    <Icon name="attach_file" size={15} />
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* b. Area Referensi (Multi-foto hingga 5 untuk gambar, 7 untuk r2v) */}
          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <span className="font-mono uppercase text-[11px] font-semibold tracking-wider text-[#cbd5e1]">
                FOTO ACUAN ({references.length}/{isImageModel ? 5 : 7})
              </span>
              {!isImageModel && (
                <span className="text-[10px] font-mono text-[#9cb080]">
                  Mode: {selectedMode === 'auto' ? `Auto → ${detectedAutoMode}` : selectedMode.toUpperCase()}
                </span>
              )}
            </div>

            {references.length > 0 && (
              <div className="flex flex-wrap gap-2 p-2.5 rounded-[8px] bg-[#070d10] border border-white/15">
                {references.map((ref, idx) => {
                  const previewSrc = withAuthUrl(
                    ref.path.startsWith('http') || ref.path.startsWith('/') ? ref.path : `/${ref.path}`
                  );
                  return (
                    <div
                      key={`${ref.path}-${idx}`}
                      className="relative w-14 h-14 rounded-lg overflow-hidden bg-[#111d22] border border-white/15 group"
                      title={ref.name}
                    >
                      <img src={previewSrc} alt={ref.name} className="w-full h-full object-cover" />
                      <button
                        type="button"
                        onClick={() => setReferences((prev) => prev.filter((_, i) => i !== idx))}
                        aria-label={`Hapus foto acuan ${idx + 1}`}
                        className="absolute top-0.5 right-0.5 w-4 h-4 rounded-full bg-black/80 text-white text-[10px] flex items-center justify-center hover:bg-rose-600 transition"
                      >
                        ×
                      </button>
                    </div>
                  );
                })}
                {references.length < (isImageModel ? 5 : 7) && (
                  <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    disabled={uploadingRef}
                    className="w-14 h-14 rounded-lg border border-dashed border-white/20 hover:border-[#9cb080] bg-white/[0.02] hover:bg-white/[0.06] flex flex-col items-center justify-center text-[#cbd5e1] text-[10px] gap-0.5 transition"
                  >
                    <Icon name="add" size={16} />
                    <span>Tambah</span>
                  </button>
                )}
              </div>
            )}

            {references.length === 0 && (
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={uploadingRef || (!isImageModel && selectedMode === 't2v')}
                className="w-full p-3 rounded-[8px] border border-dashed border-white/20 bg-[#070d10]/70 hover:bg-white/[0.04] hover:border-[#9cb080] disabled:opacity-45 flex items-center justify-between gap-3 text-left transition"
              >
                <div className="flex items-center gap-2.5">
                  <div className="w-8 h-8 rounded-[8px] bg-white/[0.05] border border-white/10 flex items-center justify-center text-[#cbd5e1]">
                    <Icon name={uploadingRef ? 'sync' : 'add'} size={16} className={uploadingRef ? 'animate-fs-spin' : ''} />
                  </div>
                  <div>
                    <p className="text-xs font-semibold text-[#f1f5f9]">
                      {uploadingRef ? 'Mengunggah foto…' : 'Tambah foto acuan'}
                    </p>
                    <p className="text-xs text-[#94a3b8]">
                      Opsional · PNG/JPG/WEBP maks. 3,5 MB (maks {isImageModel ? '5' : '7'} foto)
                    </p>
                  </div>
                </div>
                <span className="text-xs font-medium text-[#cbd5e1] px-2.5 py-1 rounded-[8px] border border-white/15 bg-white/[0.03]">
                  Pilih
                </span>
              </button>
            )}
          </div>

          {/* c. Pengaturan Output */}
          <div className="flex flex-col gap-2">
            <span className="font-mono uppercase text-[11px] font-semibold tracking-wider text-[#cbd5e1]">
              PENGATURAN OUTPUT
            </span>

            <div className={`grid ${isImageModel ? 'grid-cols-2' : 'grid-cols-4'} gap-2`}>
              {/* 1. Model */}
              <div className="relative col-span-1">
                <label className="block font-mono uppercase text-[10px] text-[#94a3b8] mb-1">
                  MODEL
                </label>
                {isModelLocked ? (
                  <div className="h-9 px-2 rounded-[8px] bg-[#070d10] border border-white/15 flex items-center gap-1.5 text-xs font-medium text-[#cbd5e1] select-none">
                    <Icon name="lock" size={12} className="text-[#94a3b8] shrink-0" />
                    <span className="truncate">{currentModel?.label || 'Azka Video'}</span>
                  </div>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => setModelPopupOpen(!modelPopupOpen)}
                      className="w-full h-9 px-2 rounded-[8px] bg-[#070d10] hover:bg-white/[0.06] border border-white/15 flex items-center justify-between gap-1 text-xs font-medium text-[#f1f5f9] transition"
                    >
                      <span className="truncate">{currentModel?.label || 'Azka Video'}</span>
                      <Icon name="arrow_drop_down" size={14} className="text-[#cbd5e1] shrink-0" />
                    </button>

                    {modelPopupOpen && (
                      <div
                        role="listbox"
                        onMouseLeave={() => setModelPopupOpen(false)}
                        className="absolute left-0 bottom-full mb-2 w-60 rounded-[12px] bg-[#0c151a] border border-white/20 p-2 z-50 shadow-2xl space-y-1"
                      >
                        <div className="px-2 py-1 font-mono uppercase text-[10px] text-[#94a3b8] border-b border-white/10">
                          PILIH ENGINE AZKA
                        </div>
                        <div className="space-y-1 pt-1">
                          {models.map((m) => (
                            <button
                              key={m.key}
                              type="button"
                              onClick={() => {
                                setSelectedModelKey(m.key);
                                if (m.options?.aspect?.length) setSelectedAspect(m.options.aspect[0]);
                                if (m.options?.duration?.length) setSelectedDuration(m.options.duration[0]);
                                setModelPopupOpen(false);
                              }}
                              className={`w-full text-left px-2.5 py-2 rounded-[8px] text-xs font-medium flex items-center justify-between transition ${
                                selectedModelKey === m.key
                                  ? 'bg-[#202c31] text-white border border-[#9cb080]/50'
                                  : 'text-[#e2e8f0] hover:bg-white/[0.06]'
                              }`}
                            >
                              <span>{m.label}</span>
                              <span className="text-[10px] font-mono text-[#94a3b8]">
                                {m.type === 'image' ? 'IMG' : 'VID'}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    )}
                  </>
                )}
              </div>

              {/* 2. Mode (Video only) */}
              {!isImageModel && (
                <div className="col-span-1">
                  <label
                    htmlFor="studio-mode-select"
                    className="block font-mono uppercase text-[10px] text-[#94a3b8] mb-1"
                  >
                    MODE
                  </label>
                  <select
                    id="studio-mode-select"
                    value={selectedMode}
                    onChange={(e) => setSelectedMode(e.target.value)}
                    className="w-full h-9 px-1.5 rounded-[8px] bg-[#070d10] hover:bg-white/[0.06] border border-white/15 text-xs font-medium text-[#f1f5f9]"
                  >
                    <option value="auto" className="bg-[#0c151a]">Auto</option>
                    <option value="t2v" className="bg-[#0c151a]">T2V</option>
                    <option value="i2v" className="bg-[#0c151a]">I2V</option>
                    <option value="r2v" className="bg-[#0c151a]">R2V</option>
                  </select>
                </div>
              )}

              {/* 3. Rasio */}
              <div className="col-span-1">
                <label
                  htmlFor="studio-aspect-select"
                  className="block font-mono uppercase text-[10px] text-[#94a3b8] mb-1"
                >
                  RASIO
                </label>
                <select
                  id="studio-aspect-select"
                  value={selectedAspect}
                  onChange={(e) => setSelectedAspect(e.target.value)}
                  className="w-full h-9 px-2 rounded-[8px] bg-[#070d10] hover:bg-white/[0.06] border border-white/15 text-xs font-medium text-[#f1f5f9]"
                >
                  {(currentModel?.options?.aspect || (isImageModel ? ['1:1', '4:5', '9:16', '16:9'] : ['9:16', '16:9', '1:1'])).map((asp: string) => (
                    <option key={asp} value={asp} className="bg-[#0c151a] text-white">
                      {asp}
                    </option>
                  ))}
                </select>
              </div>

              {/* 4. Durasi (Video only) */}
              {!isImageModel && (
                <div className="col-span-1">
                  <label
                    htmlFor="studio-duration-select"
                    className="block font-mono uppercase text-[10px] text-[#94a3b8] mb-1"
                  >
                    DURASI
                  </label>
                  <select
                    id="studio-duration-select"
                    value={selectedDuration}
                    onChange={(e) => setSelectedDuration(Number(e.target.value))}
                    className="w-full h-9 px-2 rounded-[8px] bg-[#070d10] hover:bg-white/[0.06] border border-white/15 text-xs font-medium text-[#f1f5f9]"
                  >
                    {(currentModel?.options?.duration || [5, 8, 10, 15]).map((dur: number) => (
                      <option key={dur} value={dur} className="bg-[#0c151a] text-white">
                        {dur} dtk
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
          </div>

          {/* d. Ringkasan Kuota */}
          <div className="px-3 py-2.5 rounded-[8px] bg-[#070d10] border border-white/10 flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-[#e2e8f0]">
              API: <strong className="text-[#10b981]">Unlimited</strong> · Kuota harian:{' '}
              <strong className="text-white">{remainingQuota}/{quota?.limit ?? 35}</strong>
            </span>
            {isPromptTooShort && (
              <span className="text-xs text-[#ffd28a]">Min. 3 karakter</span>
            )}
            {isKeyMissing && (
              <span className="text-xs text-rose-400">Key belum aktif</span>
            )}
          </div>

          {/* e. Tombol Generate */}
          <div className="sticky bottom-0 lg:static z-30 pt-2 lg:pt-0 bg-[#0c151a] pb-1 lg:pb-0">
            <button
              type="button"
              onClick={handleGenerate}
              disabled={isGenerateDisabled}
              title={generateTooltip}
              className="w-full h-11 px-4 rounded-[8px] bg-[#4f46e5] hover:bg-[#4338ca] text-sm font-semibold text-white shadow-lg shadow-indigo-600/25 flex items-center justify-center gap-2 disabled:opacity-45 disabled:cursor-not-allowed transition"
            >
              {isProcessing ? (
                <>
                  <Icon name="sync" size={16} className="animate-fs-spin" />
                  <span>Sedang membuat…</span>
                </>
              ) : (
                <>
                  <Icon name="bolt" size={16} />
                  <span>Generate {isImageModel ? 'Gambar' : 'Video'}</span>
                </>
              )}
            </button>
            <p className="text-center text-xs text-[#94a3b8] mt-2">
              1 kunci = 1 proses aktif · Pintasan: <span className="text-[#cbd5e1] font-medium">Ctrl+Enter</span>
            </p>
          </div>
        </section>

        {/* KOLOM KANAN: PREVIEW & RIWAYAT SESI INI */}
        <section
          aria-label="Area Pratinjau Hasil"
          className="flex-1 min-w-0 w-full flex flex-col items-center gap-4"
        >
          <div className="w-full max-w-[440px] flex items-center justify-between px-1 text-xs">
            <span className="font-mono uppercase text-[11px] font-semibold tracking-wider text-[#cbd5e1]">
              {formatOfficeName(user?.division_id)}
            </span>
            <span className="flex items-center gap-2 text-[#e2e8f0] font-medium">
              <span className={`w-2 h-2 rounded-full ${statusDotColor}`} />
              <span>{statusLabel}</span>
            </span>
          </div>

          <div
            className={`relative rounded-[12px] overflow-hidden bg-[#050c10] border border-white/15 shadow-2xl flex flex-col items-center justify-center ${
              previewAspect === '16:9'
                ? 'w-full max-w-[680px] aspect-video'
                : previewAspect === '1:1'
                ? 'w-full max-w-[420px] aspect-square'
                : previewAspect === '4:5'
                ? 'w-[280px] sm:w-[320px] aspect-[4/5] max-h-[calc(100vh-220px)]'
                : 'w-[260px] sm:w-[290px] lg:w-[300px] aspect-[9/16] max-h-[calc(100vh-220px)]'
            }`}
          >
            {effectiveTask?.status === 'completed' && effectiveTask.result_url ? (
              effectiveTask.media_type === 'video' ? (
                <video
                  key={effectiveTask.result_url}
                  src={withAuthUrl(effectiveTask.result_url)}
                  controls
                  autoPlay
                  muted
                  loop
                  playsInline
                  className="w-full h-full object-cover"
                />
              ) : (
                <img
                  src={withAuthUrl(effectiveTask.result_url)}
                  alt={effectiveTask.prompt || 'Hasil generasi'}
                  className="w-full h-full object-cover"
                />
              )
            ) : effectiveTask && ['queued', 'generating', 'downloading'].includes(effectiveTask.status) ? (
              <div className="w-full h-full p-6 flex flex-col items-center justify-center text-center relative">
                <div className="absolute inset-3 rounded-[8px] bg-gradient-to-b from-white/[0.04] via-white/[0.08] to-white/[0.03] animate-pulse pointer-events-none" />
                <div className="relative z-10 flex flex-col items-center gap-4 max-w-[230px]">
                  <div className="w-12 h-12 rounded-full bg-[#111d22] border border-[#f59e0b]/40 flex items-center justify-center text-[#ffd28a]">
                    <Icon name="sync" size={22} className="animate-fs-spin" />
                  </div>
                  <div className="space-y-1">
                    <p className="text-sm font-semibold text-white">
                      {effectiveTask.status === 'queued'
                        ? 'Menunggu Giliran Antrean…'
                        : effectiveTask.status === 'downloading'
                        ? 'Menyimpan Hasil (98%)…'
                        : `Memproses di Azka (${effectiveTask.provider_pct || 12}%)`}
                    </p>
                    <p className="text-xs text-[#cbd5e1]">
                      Estimasi: ±{fmtDuration(effectiveTask.est_seconds || 45)}
                    </p>
                  </div>
                  <div className="w-full h-2 rounded-full bg-white/10 overflow-hidden">
                    <div
                      className="h-full bg-[#f59e0b] transition-all duration-500"
                      style={{
                        width: `${
                          effectiveTask.status === 'downloading'
                            ? 98
                            : Math.max(12, effectiveTask.provider_pct || 12)
                        }%`,
                      }}
                    />
                  </div>
                  <button
                    type="button"
                    onClick={handleCancelTask}
                    className="mt-2 px-4 py-2 rounded-[8px] border border-white/20 bg-[#0c151a]/90 hover:bg-rose-500/20 hover:border-rose-400/40 text-xs font-medium text-[#f1f5f9] flex items-center gap-1.5 transition"
                  >
                    <Icon name="close" size={14} />
                    <span>Batal</span>
                  </button>
                </div>
              </div>
            ) : effectiveTask?.status === 'failed' ? (
              <div className="w-full h-full p-6 flex flex-col items-center justify-center text-center gap-4">
                <div className="w-12 h-12 rounded-full bg-rose-500/15 border border-rose-400/30 flex items-center justify-center text-rose-300">
                  <Icon name="error" size={24} />
                </div>
                <div className="space-y-2 max-w-[240px]">
                  <p className="text-sm font-bold text-white">Pembuatan Gagal</p>
                  <p className="text-xs text-[#e2e8f0] leading-relaxed">
                    {humanizeError(effectiveTask.error)}
                  </p>
                  <p className="text-xs text-[#9cb080] font-medium pt-1">
                    Kuota harian Anda telah dikembalikan.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={handleRetryTask}
                  className="px-4 py-2 rounded-[8px] border border-white/20 bg-white/[0.06] hover:bg-white/15 text-xs font-semibold text-white flex items-center gap-1.5 transition"
                >
                  <Icon name="replay" size={14} />
                  <span>Coba lagi</span>
                </button>
              </div>
            ) : (
              <div className="w-full h-full p-6 flex flex-col items-center justify-center text-center gap-3">
                <div className="w-12 h-12 rounded-[12px] bg-white/[0.04] border border-white/10 flex items-center justify-center text-[#9cb080]">
                  <Icon name="movie_edit" size={24} />
                </div>
                <p className="text-xs text-[#cbd5e1] leading-relaxed max-w-[210px]">
                  Belum ada hasil. Tulis prompt lalu klik Generate.
                </p>
              </div>
            )}
          </div>

          {effectiveTask?.status === 'completed' && effectiveTask.result_url && (
            <div className="flex flex-wrap items-center justify-center gap-2">
              <a
                href={withAuthUrl(effectiveTask.result_url)}
                download
                className="px-3 py-2 rounded-[8px] border border-white/15 bg-[#0c151a] hover:bg-white/10 text-xs font-medium text-[#f1f5f9] flex items-center gap-1.5 transition"
              >
                <Icon name="download" size={15} />
                <span>Unduh</span>
              </a>

              <button
                type="button"
                onClick={() => {
                  if (effectiveTask.prompt) setPrompt(effectiveTask.prompt);
                  textareaRef.current?.focus();
                }}
                className="px-3 py-2 rounded-[8px] border border-white/15 bg-[#0c151a] hover:bg-white/10 text-xs font-medium text-[#f1f5f9] flex items-center gap-1.5 transition"
              >
                <Icon name="replay" size={15} />
                <span>Generate ulang</span>
              </button>

              {effectiveTask.media_type === 'image' && (
                <button
                  type="button"
                  onClick={handleUseAsReference}
                  className="px-3 py-2 rounded-[8px] border border-white/15 bg-[#0c151a] hover:bg-white/10 text-xs font-medium text-[#f1f5f9] flex items-center gap-1.5 transition"
                >
                  <Icon name="image" size={15} />
                  <span>Pakai sebagai referensi</span>
                </button>
              )}
            </div>
          )}

          {tasks.length > 0 && (
            <div className="w-full max-w-[520px] rounded-[12px] bg-[#0c151a] border border-white/15 p-3 flex flex-col gap-2">
              <div className="flex items-center justify-between">
                <span className="font-mono uppercase text-[10px] font-semibold tracking-wider text-[#cbd5e1]">
                  RIWAYAT SESI INI
                </span>
                <span className="text-xs text-[#94a3b8]">{tasks.length} hasil</span>
              </div>

              <div className="flex items-center gap-2 overflow-x-auto pb-1">
                {tasks.map((t, idx) => {
                  const isSelected = effectiveTask?.task_id === t.task_id;
                  return (
                    <button
                      key={t.task_id}
                      type="button"
                      onClick={() => setActiveTask(t)}
                      title={`Tampilkan hasil #${idx + 1}: ${t.prompt || ''}`}
                      className={`relative w-12 h-16 rounded-[8px] overflow-hidden shrink-0 border transition ${
                        isSelected
                          ? 'border-[#9cb080] ring-2 ring-[#9cb080]/40'
                          : 'border-white/15 hover:border-white/40 opacity-80 hover:opacity-100'
                      }`}
                    >
                      {t.result_url ? (
                        t.media_type === 'video' ? (
                          <video src={withAuthUrl(t.result_url)} muted playsInline className="w-full h-full object-cover" />
                        ) : (
                          <img src={withAuthUrl(t.result_url)} alt="" className="w-full h-full object-cover" />
                        )
                      ) : t.status === 'failed' ? (
                        <div className="w-full h-full bg-rose-950/60 flex items-center justify-center text-rose-300">
                          <Icon name="error" size={16} />
                        </div>
                      ) : (
                        <div className="w-full h-full bg-[#111d22] flex items-center justify-center text-[10px] font-medium text-[#ffd28a]">
                          {t.provider_pct ? `${t.provider_pct}%` : '…'}
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
