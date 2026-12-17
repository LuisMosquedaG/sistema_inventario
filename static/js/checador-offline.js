(function (global) {
    'use strict';

    const DB_NAME = 'checador_offline_db';
    const DB_VERSION = 1;
    const STORE_BUNDLES = 'bundles';
    const STORE_QUEUE = 'queue';
    const FACE_DISTANCE_THRESHOLD = 0.56;

    let dbPromise = null;
    let syncInProgress = false;

    function openDB() {
        if (dbPromise) return dbPromise;
        dbPromise = new Promise((resolve, reject) => {
            if (!('indexedDB' in global)) {
                reject(new Error('IndexedDB no disponible en este navegador.'));
                return;
            }
            const req = indexedDB.open(DB_NAME, DB_VERSION);
            req.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains(STORE_BUNDLES)) {
                    db.createObjectStore(STORE_BUNDLES, { keyPath: 'key' });
                }
                if (!db.objectStoreNames.contains(STORE_QUEUE)) {
                    db.createObjectStore(STORE_QUEUE, { keyPath: 'offline_uuid' });
                }
            };
            req.onsuccess = (e) => resolve(e.target.result);
            req.onerror = (e) => reject(e.target.error || new Error('Error abriendo IndexedDB'));
        });
        return dbPromise;
    }

    function txStore(storeName, mode, fn) {
        return openDB().then((db) => new Promise((resolve, reject) => {
            const tx = db.transaction(storeName, mode);
            const store = tx.objectStore(storeName);
            const req = fn(store);
            if (req && typeof req.onsuccess !== 'undefined') {
                req.onsuccess = () => resolve(req.result);
                req.onerror = () => reject(req.error);
            } else {
                tx.oncomplete = () => resolve();
                tx.onerror = () => reject(tx.error);
            }
        }));
    }

    function generateUUID() {
        if (global.crypto && typeof global.crypto.randomUUID === 'function') {
            return global.crypto.randomUUID();
        }
        return 'off_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 12);
    }

    function getCookie(name) {
        const cookies = document.cookie ? document.cookie.split(';') : [];
        for (let i = 0; i < cookies.length; i++) {
            const c = cookies[i].trim();
            if (c.startsWith(name + '=')) {
                return decodeURIComponent(c.slice(name.length + 1));
            }
        }
        return '';
    }

    function getCsrfToken() {
        const fromCookie = getCookie('csrftoken');
        if (fromCookie) return fromCookie;
        const input = document.querySelector('input[name="csrfmiddlewaretoken"]');
        return input ? input.value : '';
    }

    async function requestPersistentStorage() {
        try {
            if (navigator.storage && navigator.storage.persist) {
                await navigator.storage.persist();
            }
        } catch (e) {}
    }

    async function registrarServiceWorker() {
        if (!('serviceWorker' in navigator)) return null;
        try {
            const reg = await navigator.serviceWorker.register('/sw-checador.js', { scope: '/' });
            return reg;
        } catch (e) {
            return null;
        }
    }

    async function guardarBundle(modo, data) {
        if (!data || !data.success) return null;
        const record = {
            key: modo,
            server_time_ms: data.server_time_ms || Date.now(),
            client_wall_ms: Date.now(),
            perf_now_ms: typeof performance !== 'undefined' ? performance.now() : 0,
            empleado: data.empleado || null,
            empleados: data.empleados || [],
            updated_at: Date.now(),
        };
        try {
            await txStore(STORE_BUNDLES, 'readwrite', (s) => s.put(record));
        } catch (e) {}
        return record;
    }

    async function obtenerBundle(modo) {
        try {
            return await txStore(STORE_BUNDLES, 'readonly', (s) => s.get(modo));
        } catch (e) {
            return null;
        }
    }

    async function actualizarBundleDesdeServidor(modo, bundleUrl) {
        if (!navigator.onLine) {
            return await obtenerBundle(modo);
        }
        try {
            const resp = await fetch(`${bundleUrl}?modo=${encodeURIComponent(modo)}&_=${Date.now()}`, {
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
            });
            if (!resp.ok) return await obtenerBundle(modo);
            const ct = resp.headers.get('content-type') || '';
            if (!ct.includes('application/json')) return await obtenerBundle(modo);
            const data = await resp.json();
            if (data && data.success) {
                return await guardarBundle(modo, data);
            }
        } catch (e) {}
        return await obtenerBundle(modo);
    }

    function calcularTimestampSeguroMs(bundle) {
        const nowWall = Date.now();
        if (!bundle || !bundle.server_time_ms) return nowWall;
        // Si la página no se recargó desde que obtuvimos server_time_ms, usamos reloj monotónico (inmune a cambios de reloj del SO)
        if (
            typeof performance !== 'undefined' &&
            typeof bundle.perf_now_ms === 'number' &&
            global.__checadorPageSessionId === bundle.__sessionId &&
            performance.now() >= bundle.perf_now_ms
        ) {
            return Math.round(bundle.server_time_ms + (performance.now() - bundle.perf_now_ms));
        }
        // Fallback entre recargas: aplicamos el desfase servidor-cliente capturado al sincronizar
        const offset = (bundle.server_time_ms - (bundle.client_wall_ms || nowWall));
        // Acotar desfase razonable (+/- 12h) para evitar saltos por zonas horarias raras
        const boundedOffset = Math.max(-43200000, Math.min(43200000, offset));
        return Math.round(nowWall + boundedOffset);
    }

    function compararDescriptores(descA, descB) {
        if (!Array.isArray(descA) || !Array.isArray(descB) || descA.length !== 128 || descB.length !== 128) {
            return { coincide: false, dist: 999, similitud: 0 };
        }
        let distSq = 0;
        let dot = 0;
        let normA = 0;
        let normB = 0;
        for (let i = 0; i < 128; i++) {
            const a = Number(descA[i]) || 0;
            const b = Number(descB[i]) || 0;
            const diff = a - b;
            distSq += diff * diff;
            dot += a * b;
            normA += a * a;
            normB += b * b;
        }
        const dist = Math.sqrt(distSq);
        const denom = Math.sqrt(normA) * Math.sqrt(normB);
        const cosSim = denom > 0 ? dot / denom : 0;
        const similitud = Math.round(Math.max(0, Math.min(100, cosSim * 100)) * 10) / 10;
        return { coincide: dist <= FACE_DISTANCE_THRESHOLD, dist, similitud };
    }

    async function verificarRostroOffline(modo, descriptorActual) {
        const bundle = await obtenerBundle(modo);
        if (!bundle) {
            return { ok: false, error: 'No hay perfiles faciales guardados en este dispositivo para validar sin internet.' };
        }
        if (modo === 'kiosco') {
            const lista = bundle.empleados || [];
            if (!lista.length) {
                return { ok: false, error: 'No hay rostros en caché offline en este Kiosco.' };
            }
            let mejor = null;
            let mejorDist = 999;
            let mejorSim = 0;
            for (const emp of lista) {
                const res = compararDescriptores(descriptorActual, emp.descriptor_facial);
                if (res.coincide && res.dist < mejorDist) {
                    mejor = emp;
                    mejorDist = res.dist;
                    mejorSim = res.similitud;
                }
            }
            if (!mejor) {
                return { ok: false, error: 'Rostro no reconocido en el caché offline. Verifica iluminación o espera conexión.' };
            }
            return { ok: true, empleado: mejor, similitud: mejorSim, bundle };
        }

        const emp = bundle.empleado;
        if (!emp || !emp.descriptor_facial) {
            return { ok: false, error: 'Tu perfil facial aún no está guardado para modo sin conexión.' };
        }
        if (emp.estado && emp.estado !== 'activo') {
            return { ok: false, error: 'Tu perfil no se encuentra activo.' };
        }
        const res = compararDescriptores(descriptorActual, emp.descriptor_facial);
        if (!res.coincide) {
            return { ok: false, error: 'El rostro no coincide con el colaborador registrado en este dispositivo.' };
        }
        return { ok: true, empleado: emp, similitud: res.similitud, bundle };
    }

    async function encolarChecadaOffline(modo, endpoint, fieldsObj) {
        const bundle = await obtenerBundle(modo);
        const offlineUuid = generateUUID();
        const tsMs = calcularTimestampSeguroMs(bundle);
        const item = {
            offline_uuid: offlineUuid,
            modo,
            endpoint,
            fields: Object.assign({}, fieldsObj, {
                offline_uuid: offlineUuid,
                offline_timestamp_ms: String(tsMs),
                sincronizado_offline: '1',
            }),
            created_at_ms: tsMs,
            status: 'pending',
            error_msg: '',
        };
        await txStore(STORE_QUEUE, 'readwrite', (s) => s.put(item));
        return item;
    }

    async function listarCola() {
        try {
            const items = await txStore(STORE_QUEUE, 'readonly', (s) => s.getAll());
            return Array.isArray(items) ? items.sort((a, b) => (a.created_at_ms || 0) - (b.created_at_ms || 0)) : [];
        } catch (e) {
            return [];
        }
    }

    async function limpiarRechazadas() {
        const items = await listarCola();
        for (const it of items) {
            if (it.status === 'rejected') {
                await txStore(STORE_QUEUE, 'readwrite', (s) => s.delete(it.offline_uuid));
            }
        }
    }

    async function sincronizarCola(callbacks) {
        const cb = callbacks || {};
        if (syncInProgress || !navigator.onLine) {
            return { synced: 0, rejected: 0, sessionExpired: false };
        }
        syncInProgress = true;
        let synced = 0;
        let rejected = 0;
        let sessionExpired = false;

        try {
            const items = await listarCola();
            const pendientes = items.filter((i) => i.status === 'pending');
            if (!pendientes.length) {
                return { synced: 0, rejected: 0, sessionExpired: false };
            }

            const csrf = getCsrfToken();
            for (const item of pendientes) {
                const fd = new FormData();
                Object.entries(item.fields || {}).forEach(([k, v]) => {
                    if (v !== undefined && v !== null) fd.append(k, String(v));
                });
                if (csrf && !fd.has('csrfmiddlewaretoken')) {
                    fd.append('csrfmiddlewaretoken', csrf);
                }

                try {
                    const resp = await fetch(item.endpoint, {
                        method: 'POST',
                        body: fd,
                        headers: {
                            'X-Requested-With': 'XMLHttpRequest',
                            ...(csrf ? { 'X-CSRFToken': csrf } : {}),
                        },
                    });
                    const ct = resp.headers.get('content-type') || '';
                    if (resp.status === 401 || resp.redirected || !ct.includes('application/json')) {
                        sessionExpired = true;
                        break;
                    }
                    const data = await resp.json();
                    if (resp.ok && data && data.success) {
                        await txStore(STORE_QUEUE, 'readwrite', (s) => s.delete(item.offline_uuid));
                        synced++;
                    } else if (resp.status === 403 && data && !data.error) {
                        sessionExpired = true;
                        break;
                    } else {
                        item.status = 'rejected';
                        item.error_msg = (data && data.error) ? data.error : 'Rechazada por validación del servidor.';
                        await txStore(STORE_QUEUE, 'readwrite', (s) => s.put(item));
                        rejected++;
                    }
                } catch (netErr) {
                    // Red volvió a caer: conservamos pendiente sin tocarlo
                    break;
                }
            }
        } finally {
            syncInProgress = false;
            if (typeof cb.onAfterSync === 'function') {
                cb.onAfterSync({ synced, rejected, sessionExpired });
            }
        }
        return { synced, rejected, sessionExpired };
    }

    global.__checadorPageSessionId = generateUUID();
    global.ChecadorOffline = {
        requestPersistentStorage,
        registrarServiceWorker,
        actualizarBundleDesdeServidor,
        obtenerBundle,
        verificarRostroOffline,
        encolarChecadaOffline,
        listarCola,
        limpiarRechazadas,
        sincronizarCola,
        calcularTimestampSeguroMs,
    };
})(window);
