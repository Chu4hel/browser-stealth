"""Поверхностные JS-эмуляции: webdriver, plugins, экран, Client Hints, Permissions и mediaDevices."""

from __future__ import annotations

__all__ = ["_JS_SURFACE_PART"]

_JS_SURFACE_PART = """    // 1. Скрытие и очистка navigator.webdriver
    const navProto = Navigator.prototype || Object.getPrototypeOf(navigator);
    try {{
        delete navProto.webdriver;
    }} catch (e) {{}}
    try {{
        delete navigator.webdriver;
    }} catch (e) {{}}
    try {{
        Object.defineProperty(navProto, 'webdriver', {{
            get: webdriverGetter,
            enumerable: true,
            configurable: true,
        }});
    }} catch (e) {{}}

    {main_ua_block}

    const isMinimal = {minimal_js};

    // 2. Подмена WebGL параметров видеокарты (WebGL 1 и WebGL 2).
    // Применяется только для явно заданного GPU профиля; без профиля сохраняется
    // настоящий GPU (минимальный пресет не навязывает Windows-renderer на других ОС).
    const configuredWebGlVendor = {vendor_js};
    const configuredWebGlRenderer = {renderer_js};
    if (configuredWebGlVendor !== null || configuredWebGlRenderer !== null) {{
        const webglContexts = [];
        if (typeof WebGLRenderingContext !== 'undefined') webglContexts.push(WebGLRenderingContext);
        if (typeof WebGL2RenderingContext !== 'undefined') webglContexts.push(WebGL2RenderingContext);

        for (const ctx of webglContexts) {{
            try {{
                const originalGetParameter = ctx.prototype.getParameter;
                // Proxy поверх нативной функции сохраняет [native code] в toString()
                // даже в минимальном режиме без глобальной подмены toString.
                const patchedGetParameter = new Proxy(originalGetParameter, {{
                    apply(target, thisArg, args) {{
                        const parameter = args[0];
                        // UNMASKED_VENDOR_WEBGL
                        if (parameter === 37445 && configuredWebGlVendor !== null) {{
                            return configuredWebGlVendor;
                        }}
                        // UNMASKED_RENDERER_WEBGL
                        if (parameter === 37446 && configuredWebGlRenderer !== null) {{
                            return configuredWebGlRenderer;
                        }}
                        return Reflect.apply(target, thisArg, args);
                    }}
                }});
                ctx.prototype.getParameter = makeNative(patchedGetParameter, 'getParameter');
            }} catch (e) {{}}
        }}
    }}

    if (!isMinimal) {{
        // 3. Рандомизация отпечатка Canvas с детерминированным шумом
        let nativeGetImageData = null;
        try {{
            nativeGetImageData = CanvasRenderingContext2D.prototype.getImageData;
            const originalGetImageData = nativeGetImageData;
            const patchedGetImageData = function getImageData(x, y, w, h) {{
                const imageData = originalGetImageData.apply(this, arguments);
                if (imageData && imageData.data && imageData.data.length >= 4) {{
                    const delta = pseudoRandom(x + y * 57) > 0.5 ? 1 : -1;
                    imageData.data[0] = (imageData.data[0] + delta) % 256;
                }}
                return imageData;
            }};
            CanvasRenderingContext2D.prototype.getImageData = makeNative(patchedGetImageData, 'getImageData');
        }} catch (e) {{}}

        // 3.1. Шум для toDataURL/toBlob: FingerprintJS хэширует сериализованный canvas
        // (toDataURL), поэтому шума только в getImageData недостаточно.
        try {{
            const origToDataURL = HTMLCanvasElement.prototype.toDataURL;
            const origToBlob = HTMLCanvasElement.prototype.toBlob;
            const makeNoisyClone = function makeNoisyClone(canvas) {{
                if (!canvas || !canvas.width || !canvas.height) return canvas;
                const clone = document.createElement('canvas');
                clone.width = canvas.width;
                clone.height = canvas.height;
                const ctx = clone.getContext('2d');
                if (!ctx) return canvas;
                ctx.drawImage(canvas, 0, 0);
                if (nativeGetImageData) {{
                    try {{
                        const w = Math.min(clone.width, 16);
                        const h = Math.min(clone.height, 16);
                        const img = nativeGetImageData.call(ctx, 0, 0, w, h);
                        if (img && img.data && img.data.length >= 4) {{
                            const delta = pseudoRandom(13) > 0.5 ? 1 : -1;
                            img.data[0] = (img.data[0] + delta + 256) % 256;
                            // PNG-энкодер обнуляет RGB у полностью прозрачных пикселей:
                            // поднимаем альфу на 1, чтобы шум попал в сериализацию
                            if (img.data[3] === 0) img.data[3] = 1;
                            ctx.putImageData(img, 0, 0);
                        }}
                    }} catch (e) {{}}
                }}
                return clone;
            }};
            HTMLCanvasElement.prototype.toDataURL = makeNative(function toDataURL() {{
                return origToDataURL.apply(makeNoisyClone(this), arguments);
            }}, 'toDataURL');
            if (typeof origToBlob === 'function') {{
                HTMLCanvasElement.prototype.toBlob = makeNative(function toBlob() {{
                    return origToBlob.apply(makeNoisyClone(this), arguments);
                }}, 'toBlob');
            }}
        }} catch (e) {{}}

        // 3.2. Детерминированный микрошум для AudioContext / OfflineAudioContext
        try {{
            const AudioBufferProto = typeof AudioBuffer !== 'undefined' ? AudioBuffer.prototype : null;
            if (AudioBufferProto && AudioBufferProto.getChannelData) {{
                const origGetChannelData = AudioBufferProto.getChannelData;
                AudioBufferProto.getChannelData = makeNative(function getChannelData(channel) {{
                    const data = origGetChannelData.apply(this, arguments);
                    if (data && data.length > 0) {{
                        const sampleIndex = Math.floor(pseudoRandom(channel * 101) * Math.min(data.length, 500));
                        const noise = (pseudoRandom(sampleIndex + 7) - 0.5) * 0.0000001;
                        data[sampleIndex] += noise;
                    }}
                    return data;
                }}, 'getChannelData');
            }}
        }} catch (e) {{}}
    }}

    // navigator.plugins НЕ патчим намеренно: Chrome отдает нативный PluginArray
    // (5 PDF-плагинов, элементы — настоящие Plugin). Подмена на обычный массив ломает
    // проверку `navigator.plugins instanceof PluginArray` и палится в Sannysoft
    // (строка "Plugins is of type PluginArray"). Не возвращайте фейковый список.

    // 4. Эмуляция hardwareConcurrency и deviceMemory
    try {{
        Object.defineProperty(navigator, 'hardwareConcurrency', {{
            get: makeNative(() => {concurrency_js}, 'get hardwareConcurrency'),
            enumerable: true,
            configurable: true,
        }});
        if (!{is_ios_js}) {{
            Object.defineProperty(navigator, 'deviceMemory', {{
                get: makeNative(() => {memory_js}, 'get deviceMemory'),
                enumerable: true,
                configurable: true,
            }});
        }}
    }} catch (e) {{}}

    // 5.1. Эмуляция размеров окна (outerWidth, outerHeight, screenX, screenY)
    try {{
        if (!isMinimal && typeof window !== 'undefined') {{
            const windowFrameHeight = 75 + (Math.abs(seedNum) % 18);
            const windowFrameWidth = (Math.abs(seedNum) % 3) * 8;

            Object.defineProperty(window, 'outerWidth', {{
                get: makeNative(() => (window.innerWidth || 1280) + windowFrameWidth, 'get outerWidth'),
                configurable: true,
                enumerable: true
            }});
            Object.defineProperty(window, 'outerHeight', {{
                get: makeNative(() => (window.innerHeight || 800) + windowFrameHeight, 'get outerHeight'),
                configurable: true,
                enumerable: true
            }});

            const defaultScreenTop = {screen_avail_top_js} !== null ? {screen_avail_top_js} : 0;
            const defaultScreenLeft = {screen_avail_left_js} !== null ? {screen_avail_left_js} : 0;
            Object.defineProperty(window, 'screenX', {{
                get: makeNative(() => defaultScreenLeft, 'get screenX'),
                configurable: true,
                enumerable: true
            }});
            Object.defineProperty(window, 'screenLeft', {{
                get: makeNative(() => defaultScreenLeft, 'get screenLeft'),
                configurable: true,
                enumerable: true
            }});
            Object.defineProperty(window, 'screenY', {{
                get: makeNative(() => defaultScreenTop, 'get screenY'),
                configurable: true,
                enumerable: true
            }});
            Object.defineProperty(window, 'screenTop', {{
                get: makeNative(() => defaultScreenTop, 'get screenTop'),
                configurable: true,
                enumerable: true
            }});
        }}
    }} catch (e) {{}}

    // 5.2. Эмуляция navigator.connection и navigator.getBattery (только Chromium)
    try {{
        if (!{is_ios_js} && !navigator.connection) {{
            const connectionObj = {{
                downlink: 10,
                effectiveType: '4g',
                rtt: 50,
                saveData: false,
                onchange: null
            }};
            Object.defineProperty(navigator, 'connection', {{
                get: makeNative(() => connectionObj, 'get connection'),
                enumerable: true,
                configurable: true
            }});
        }}
        if (!{is_ios_js} && !navigator.getBattery) {{
            const batteryManager = {{
                charging: true,
                chargingTime: 0,
                dischargingTime: Infinity,
                level: 1.0,
                onchargingchange: null,
                onchargingtimechange: null,
                ondischargingtimechange: null,
                onlevelchange: null
            }};
            navigator.getBattery = makeNative(function getBattery() {{
                return Promise.resolve(batteryManager);
            }}, 'getBattery');
        }}
    }} catch (e) {{}}

    // 6. Синхронизация Permissions API и Notification
    try {{
        if (navigator.permissions && navigator.permissions.query) {{
            const origQuery = navigator.permissions.query;
            const patchedQuery = function query(parameters) {{
                if (parameters && parameters.name === 'notifications' && typeof Notification !== 'undefined') {{
                    return Promise.resolve({{
                        state: Notification.permission === 'default' ? 'prompt' : Notification.permission,
                        onchange: null
                    }});
                }}
                return origQuery.apply(this, arguments);
            }};
            navigator.permissions.query = makeNative(patchedQuery, 'query');
        }}
    }} catch (e) {{}}

    // 7. Защита от извлечения прототипов через скрытый iframe (Cross-realm prototype inspection)
    if (!isMinimal) {{
        try {{
            const originalCreateElement = Document.prototype.createElement;
            Document.prototype.createElement = makeNative(function createElement(tagName, options) {{
                const element = originalCreateElement.apply(this, arguments);
                if (element && typeof tagName === 'string' && tagName.toLowerCase() === 'iframe') {{
                    element.addEventListener('load', function() {{
                        try {{
                            if (element.contentWindow) {{
                                patchSubWindow(element.contentWindow);
                            }}
                        }} catch (err) {{}}
                    }});
                }}
                return element;
            }}, 'createElement');
        }} catch (e) {{}}
    }}

    // 8. Эмуляция Client Hints (navigator.userAgentData) при наличии hints (только Chromium)
    const clientHintsData = {hints_js};
    if (clientHintsData && !{is_ios_js}) {{
        try {{
            const chBrands = clientHintsData.brands || [];
            const chBrand = chBrands.find((b) => b && /Chrome|Chromium/.test(b.brand || '')) || chBrands[0] || null;
            const chPlatform = clientHintsData.platform || 'Windows';
            const chPlatformDefaults = {{
                Windows: {{ architecture: 'x86', bitness: '64', platformVersion: '15.0.0' }},
                macOS: {{ architecture: 'arm', bitness: '64', platformVersion: '14.5.0' }},
                Linux: {{ architecture: 'x86', bitness: '64', platformVersion: '6.5.0' }},
                Android: {{ architecture: 'arm', bitness: '64', platformVersion: '14.0.0' }},
                iOS: {{ architecture: 'arm', bitness: '64', platformVersion: '17.0.0' }}
            }};
            const chDefaults = chPlatformDefaults[chPlatform] || chPlatformDefaults.Windows;
            const chFullVersion = clientHintsData.uaFullVersion || clientHintsData.ua_full_version || ((chBrand && chBrand.version ? chBrand.version : '120') + '.0.0.0');
            const chArchitecture = clientHintsData.architecture || chDefaults.architecture;
            const chBitness = clientHintsData.bitness || chDefaults.bitness;
            const chPlatformVersion = clientHintsData.platformVersion || chDefaults.platformVersion;
            const chModel = clientHintsData.model || '';
            const uaData = {{
                brands: chBrands,
                mobile: Boolean(clientHintsData.mobile),
                platform: chPlatform,
                getHighEntropyValues: makeNative(function getHighEntropyValues(hints) {{
                    return Promise.resolve({{
                        brands: chBrands,
                        mobile: Boolean(clientHintsData.mobile),
                        platform: chPlatform,
                        architecture: chArchitecture,
                        bitness: chBitness,
                        model: chModel,
                        platformVersion: chPlatformVersion,
                        uaFullVersion: chFullVersion
                    }});
                }}, 'getHighEntropyValues')
            }};
            Object.defineProperty(navigator, 'userAgentData', {{
                get: makeNative(() => uaData, 'get userAgentData'),
                enumerable: true,
                configurable: true
            }});
        }} catch (e) {{}}
    }}

    // 8.1. Синхронизация navigator.language и navigator.languages с локалью профиля
    try {{
        const __localeValue = {locale_js};
        if (typeof __localeValue === 'string' && __localeValue) {{
            const __baseLang = __localeValue.split('-')[0] || __localeValue;
            const __langs = __baseLang !== __localeValue ? [__localeValue, __baseLang] : [__localeValue];
            Object.defineProperty(navigator, 'language', {{
                get: makeNative(() => __localeValue, 'get language'),
                configurable: true,
                enumerable: true
            }});
            Object.defineProperty(navigator, 'languages', {{
                get: makeNative(() => __langs.slice(), 'get languages'),
                configurable: true,
                enumerable: true
            }});
        }}
    }} catch (e) {{}}

    // 9. Эмуляция характеристик дисплея и панели задач на Screen.prototype и объекте screen
    try {{
        if (!isMinimal && typeof window !== 'undefined') {{
            const screenProto = typeof Screen !== 'undefined' ? Screen.prototype : null;

            const targetWidth = {screen_w_js} !== null ? {screen_w_js} : (typeof screen !== 'undefined' ? screen.width : 1920);
            const targetHeight = {screen_h_js} !== null ? {screen_h_js} : (typeof screen !== 'undefined' ? screen.height : 1080);
            const targetAvailWidth = {screen_avail_w_js} !== null ? {screen_avail_w_js} : targetWidth;
            const targetAvailHeight = {screen_avail_h_js} !== null ? {screen_avail_h_js} : (targetHeight > 40 ? targetHeight - 40 : targetHeight);
            const targetAvailTop = {screen_avail_top_js} !== null ? {screen_avail_top_js} : 0;
            const targetAvailLeft = {screen_avail_left_js} !== null ? {screen_avail_left_js} : 0;

            const screenProps = {{
                width: targetWidth,
                height: targetHeight,
                availWidth: targetAvailWidth,
                availHeight: targetAvailHeight,
                availTop: targetAvailTop,
                availLeft: targetAvailLeft,
                colorDepth: {color_depth_js} !== null ? {color_depth_js} : 24,
                pixelDepth: {color_depth_js} !== null ? {color_depth_js} : 24,
            }};

            for (const [propName, propVal] of Object.entries(screenProps)) {{
                const getterFn = makeNative(() => propVal, `get ${{propName}}`);
                if (screenProto) {{
                    try {{
                        Object.defineProperty(screenProto, propName, {{
                            get: getterFn,
                            configurable: true,
                            enumerable: true
                        }});
                    }} catch (e) {{}}
                }}
                if (typeof screen !== 'undefined') {{
                    try {{
                        Object.defineProperty(screen, propName, {{
                            get: getterFn,
                            configurable: true,
                            enumerable: true
                        }});
                    }} catch (e) {{}}
                }}
            }}

            if ({dpr_js} !== null) {{
                Object.defineProperty(window, 'devicePixelRatio', {{
                    get: makeNative(() => {dpr_js}, 'get devicePixelRatio'),
                    configurable: true,
                    enumerable: true
                }});
            }}
        }}
    }} catch (e) {{}}

    // 10. Эмуляция медиа-устройств (navigator.mediaDevices.enumerateDevices) с учетом локали и разрешений
    try {{
        if (typeof navigator !== 'undefined') {{
            if (!navigator.mediaDevices) {{
                navigator.mediaDevices = {{}};
            }}

            let mediaAccessGranted = false;

            // Отслеживаем предоставление разрешений через getUserMedia
            if (navigator.mediaDevices.getUserMedia) {{
                const origGetUserMedia = navigator.mediaDevices.getUserMedia;
                navigator.mediaDevices.getUserMedia = makeNative(function getUserMedia(constraints) {{
                    mediaAccessGranted = true;
                    if (origGetUserMedia) {{
                        return origGetUserMedia.apply(this, arguments);
                    }}
                    return Promise.reject(new DOMException('Permission denied', 'NotAllowedError'));
                }}, 'getUserMedia');
            }}

            const rawDevices = {devices_js};
            const defaultDevicesEn = [
                {{
                    deviceId: 'default',
                    kind: 'audioinput',
                    label: 'Internal Microphone (Realtek High Definition Audio)',
                    groupId: 'group_audio_default'
                }},
                {{
                    deviceId: 'default',
                    kind: 'audiooutput',
                    label: 'Speakers (Realtek High Definition Audio)',
                    groupId: 'group_audio_default'
                }}
            ];
            const defaultDevicesRu = [
                {{
                    deviceId: 'default',
                    kind: 'audioinput',
                    label: 'Встроенный микрофон (Realtek Audio)',
                    groupId: 'group_audio_default'
                }},
                {{
                    deviceId: 'default',
                    kind: 'audiooutput',
                    label: 'Динамики (Realtek Audio)',
                    groupId: 'group_audio_default'
                }}
            ];

            const activeLocale = ({locale_js} || (navigator.language || (navigator.languages && navigator.languages[0]) || 'en-US')).toLowerCase();
            const isRuLocale = activeLocale.startsWith('ru');
            const defaultFakeDevices = isRuLocale ? defaultDevicesRu : defaultDevicesEn;

            const targetDevices = Array.isArray(rawDevices) && rawDevices.length > 0 ? rawDevices : defaultFakeDevices;

            const makeMediaDeviceInfo = (d, granted) => {{
                return {{
                    deviceId: granted ? (d.deviceId || d.device_id || 'default') : '',
                    kind: d.kind || 'audiooutput',
                    label: granted ? (d.label || '') : '',
                    groupId: granted ? (d.groupId || d.group_id || 'default') : '',
                    toJSON: function toJSON() {{
                        return {{
                            deviceId: this.deviceId,
                            kind: this.kind,
                            label: this.label,
                            groupId: this.groupId
                        }};
                    }}
                }};
            }};

            const origEnumerate = navigator.mediaDevices.enumerateDevices;
            const fakeEnumerateDevices = function enumerateDevices() {{
                if (origEnumerate) {{
                    return origEnumerate.apply(this, arguments).then((devices) => {{
                        if (Array.isArray(devices) && devices.length > 0) {{
                            const hasRealLabels = devices.some((d) => d && typeof d.label === 'string' && d.label.length > 0);
                            if (hasRealLabels) {{
                                mediaAccessGranted = true;
                                return devices;
                            }}
                            return targetDevices.map((d) => makeMediaDeviceInfo(d, mediaAccessGranted));
                        }}
                        return targetDevices.map((d) => makeMediaDeviceInfo(d, mediaAccessGranted));
                    }}).catch(() => {{
                        return targetDevices.map((d) => makeMediaDeviceInfo(d, mediaAccessGranted));
                    }});
                }}
                return Promise.resolve(targetDevices.map((d) => makeMediaDeviceInfo(d, mediaAccessGranted)));
            }};

            navigator.mediaDevices.enumerateDevices = makeNative(fakeEnumerateDevices, 'enumerateDevices');
        }}
    }} catch (e) {{}}

    {touch_block}

    {motion_block}

    {orientation_block}

    {ios_block}
}})();"""
