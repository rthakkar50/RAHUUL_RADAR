import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import '../auth/admin_auth_manager.dart';
import '../auth/trading_auth_manager.dart';
import '../config/qa_config.dart';

enum NetworkState {
  connecting,
  discovering,
  checking,
  online,
  local,
  tunnel,
  render,
  offline,
  error,
}

class NetworkManager {
  static final NetworkManager _instance = NetworkManager._internal();
  static NetworkManager get instance => _instance;

  /// Default production Admin origin allowlist — empty (fails closed).
  static const Set<String> _defaultApprovedAdminOrigins = <String>{};

  /// Instance-bound immutable approved origins.
  final Set<String> _approvedAdminOrigins;

  NetworkManager._internal({Set<String>? approvedOrigins})
      : _approvedAdminOrigins = Set.unmodifiable(approvedOrigins ?? _defaultApprovedAdminOrigins);

  /// Isolated constructor for hermetic dependency injection in unit tests and staging.
  /// Eliminates mutable global state: each instance holds its own immutable allowlist.
  @visibleForTesting
  NetworkManager.isolated({Set<String>? approvedAdminOrigins})
      : _approvedAdminOrigins = Set.unmodifiable(approvedAdminOrigins ?? _defaultApprovedAdminOrigins);

  /// Read-only accessor for this instance's approved origins.
  Set<String> get approvedAdminOrigins => _approvedAdminOrigins;

  /// Validates whether [urlString] matches this instance's immutable approved origins.
  bool isTrustedAdminTarget(String urlString) {
    final trimmed = urlString.trim();
    if (trimmed.isEmpty) return false;

    Uri? uri;
    try {
      uri = Uri.parse(trimmed);
      if (!uri.hasScheme || uri.host.isEmpty) {
        return false;
      }
    } catch (_) {
      return false;
    }

    // 1. Defeat userinfo spoofing (e.g. user:pass@host or host@evil.com)
    if (uri.userInfo.isNotEmpty) {
      return false;
    }

    // 2. Transport must be HTTPS
    final scheme = uri.scheme.toLowerCase();
    if (scheme != 'https') {
      return false;
    }

    // 3. Strict RFC 6454 origin comparison: <scheme>://<host>:<port>
    final host = uri.host.toLowerCase();
    final effectivePort = uri.hasPort ? uri.port : 443;
    final targetOrigin = '$scheme://$host:$effectivePort';

    return _approvedAdminOrigins.contains(targetOrigin);
  }

  /// Evaluates whether an Authorization header matches an expected Admin Token.
  /// - Case-insensitive scheme: 'Bearer', 'bearer', 'BEARER'
  /// - Case-sensitive token: exact equality against [expectedToken]
  static bool isMatchingBearer(String? authHeaderValue, String? expectedToken) {
    if (authHeaderValue == null || expectedToken == null || expectedToken.isEmpty) {
      return false;
    }
    final trimmed = authHeaderValue.trim();
    final parts = trimmed.split(RegExp(r'\s+'));
    if (parts.length != 2) {
      return false;
    }
    if (parts[0].toLowerCase() != 'bearer') {
      return false;
    }
    return parts[1] == expectedToken;
  }

  static const String keyUserSavedUrl = 'user_saved_url';
  static const String keyLastWorkingServer = 'last_working_server';
  static const String keyUserTunnelUrl = 'user_tunnel_url';
  static const String keyPort = 'api_port';
  static const String keyEnv = 'api_env';

  static const String defaultProductionUrl = 'https://rahuulradar.duckdns.org';

  static const String defaultRenderUrl = defaultProductionUrl;

  /// Approved loopback development hosts permitted for plaintext HTTP in non-release mode only.
  static const Set<String> approvedLoopbackHosts = {
    '127.0.0.1',
    'localhost',
    '10.0.2.2',
  };

  /// Determines whether a target URL is secure for transmitting trading credentials.
  /// - HTTPS endpoints are always considered secure.
  /// - HTTP endpoints are ONLY allowed for approved loopback development hosts
  ///   (127.0.0.1, localhost, 10.0.2.2) in non-release mode.
  /// - Public IPs (e.g. 80.225.242.87), LAN IPs (e.g. 192.168.x.x), and unencrypted
  ///   domains are NEVER considered secure for credential transport.
  static bool isSecureTransportTarget(String urlString) {
    final trimmed = urlString.trim();
    if (trimmed.isEmpty) return false;

    Uri? uri;
    try {
      uri = Uri.parse(trimmed);
      if (!uri.hasScheme) {
        return false;
      }
    } catch (_) {
      return false;
    }

    final scheme = uri.scheme.toLowerCase();
    if (scheme == 'https') {
      return true;
    }

    if (scheme == 'http') {
      final host = uri.host.toLowerCase();
      if (QaConfig.isQaMode) {
        return QaConfig.approvedLoopbackHosts.contains(host);
      }
      // In production release builds, plaintext HTTP must never carry credentials
      if (kReleaseMode) {
        return false;
      }
      return approvedLoopbackHosts.contains(host);
    }

    return false;
  }

  /// Evaluates whether an HTTP redirect target is safe against protocol downgrades.
  /// Prohibits downgrading from HTTPS to HTTP.
  /// Prohibits redirecting to an insecure non-loopback HTTP endpoint.
  static bool isSafeRedirect({required Uri originalUri, required Uri redirectUri}) {
    if (originalUri.isScheme('https') && !redirectUri.isScheme('https')) {
      return false;
    }
    return isSecureTransportTarget(redirectUri.toString());
  }

  /// LEGACY STATIC SANITIZER: 100% source-compatible with existing static callers.
  /// Preserves legitimate unrelated OAuth/Basic credentials on same-origin safe HTTPS
  /// without requiring the production Admin origin allowlist.
  /// Unconditionally purges X-Admin-Token and matching Admin Bearer entries.
  static Map<String, String> sanitizeHeadersForRedirect({
    required Map<String, String> headers,
    required Uri originalUri,
    required Uri redirectUri,
  }) {
    final sanitized = Map<String, String>.from(headers);
    final isSameOrigin = originalUri.scheme.toLowerCase() == redirectUri.scheme.toLowerCase() &&
        originalUri.host.toLowerCase() == redirectUri.host.toLowerCase() &&
        originalUri.port == redirectUri.port;

    final isSafe = isSafeRedirect(originalUri: originalUri, redirectUri: redirectUri);
    final destinationIsHttps = redirectUri.isScheme('https');

    // 1. X-Api-Key sanitization (existing behavior preserved)
    if (!isSameOrigin || !isSafe) {
      sanitized.removeWhere((k, _) => k.toLowerCase() == 'x-api-key');
    }

    // 2. Routine static traffic must NEVER forward X-Admin-Token
    sanitized.removeWhere((k, _) => k.toLowerCase() == 'x-admin-token');

    // 3. Authorization sanitization:
    // Cross-origin, downgrade, or unsafe destination removes ALL Authorization entries
    final isSameOriginSafeHttps = isSameOrigin && destinationIsHttps && isSafe;

    if (!isSameOriginSafeHttps) {
      sanitized.removeWhere((k, _) => k.toLowerCase() == 'authorization');
    } else {
      // On same-origin safe HTTPS, remove every entry matching the singleton's cached Admin Bearer
      final adminToken = _instance._cachedAdminToken;
      if (adminToken != null && adminToken.isNotEmpty) {
        sanitized.removeWhere((k, v) =>
            k.toLowerCase() == 'authorization' &&
            isMatchingBearer(v, adminToken));
      }
      // Legitimate unrelated OAuth/Basic entries are preserved
    }

    return sanitized;
  }

  /// INSTANCE-BOUND ADMIN SANITIZER: Category 2 Admin requests.
  /// Enforces mandatory per-instance approved HTTPS origin allowlist.
  /// Handles mixed-case duplicate headers, conflict rejection, and canonical normalization.
  Map<String, String> sanitizeHeadersForRedirectWithAdmin({
    required Map<String, String> headers,
    required Uri originalUri,
    required Uri redirectUri,
  }) {
    final sanitized = Map<String, String>.from(headers);

    final isSameOrigin = originalUri.scheme.toLowerCase() == redirectUri.scheme.toLowerCase() &&
        originalUri.host.toLowerCase() == redirectUri.host.toLowerCase() &&
        originalUri.port == redirectUri.port;

    final isSafe = isSafeRedirect(originalUri: originalUri, redirectUri: redirectUri);

    // 1. Trading API Key sanitization
    if (!isSameOrigin || !isSafe) {
      sanitized.removeWhere((k, _) => k.toLowerCase() == 'x-api-key');
    }

    // 2. Transport & Origin Authorization Boundary
    final destinationIsHttps = redirectUri.isScheme('https');
    final destinationIsTrusted = isTrustedAdminTarget(redirectUri.toString());
    final isSameOriginApprovedHttps = isSameOrigin && destinationIsHttps && isSafe && destinationIsTrusted;

    // Cross-origin, downgrade, or unapproved destination removes ALL Authorization & X-Admin-Token
    if (!isSameOriginApprovedHttps) {
      sanitized.removeWhere((k, _) => k.toLowerCase() == 'authorization');
      sanitized.removeWhere((k, _) => k.toLowerCase() == 'x-admin-token');
      return sanitized;
    }

    // 3. Destination is verified same-origin approved HTTPS
    // Inspect ALL case-insensitive X-Admin-Token entries
    final adminTokenEntries = sanitized.entries
        .where((e) => e.key.toLowerCase() == 'x-admin-token')
        .toList();

    // Strip all existing variants to prevent duplicate forwarding
    sanitized.removeWhere((k, _) => k.toLowerCase() == 'x-admin-token');

    final trustedToken = _cachedAdminToken;

    if (adminTokenEntries.isNotEmpty &&
        trustedToken != null &&
        trustedToken.isNotEmpty) {
      // If ANY entry mismatches (conflicting or forged), fail closed (no token preserved)
      final allMatch = adminTokenEntries.every((e) => e.value == trustedToken);
      if (allMatch) {
        // Normalize to exactly one canonical header
        sanitized['X-Admin-Token'] = trustedToken;
      }
    }

    // Legitimate unrelated OAuth/Basic credentials and exact Admin Bearer are preserved
    return sanitized;
  }
  static const List<String> localWifiCandidates = [
    'http://192.168.29.57:8000',
    'http://192.168.29.45:8000',
    'http://10.0.2.2:8000',
  ];

  static const List<String> desktopLocalCandidates = [
    'http://127.0.0.1:8000',
    'http://localhost:8000',
  ];

  static bool isValidCandidateUrl(String rawUrl) {
    final trimmed = rawUrl.trim();
    if (trimmed.isEmpty) return false;
    final uri = Uri.tryParse(trimmed);
    if (uri == null || !uri.hasScheme) return false;
    if (!uri.isScheme('http') && !uri.isScheme('https')) return false;
    return uri.host.trim().isNotEmpty;
  }

  bool isProduction() => !QaConfig.isQaMode && (_env == 'Production' || kReleaseMode);

  NetworkState _state = NetworkState.connecting;
  String _activeUrl = defaultRenderUrl;
  String _userSavedUrl = defaultRenderUrl;
  String _lastWorkingUrl = defaultRenderUrl;
  String _userTunnelUrl = '';
  String _port = '8000';
  String _env = 'Production';
  String? _cachedTradingKey;
  String? _cachedAdminToken;

  String _discoverySource = 'Default Cloud';
  String _failureReason = 'None';
  int _latencyMs = 0;
  DateTime? _lastPingTime;
  String _pythonVersion = 'Unknown';
  String _marketStatus = 'UNKNOWN';
  String _serverVersion = '1.0.0';
  String _provider = 'UNKNOWN';
  String _providerHealth = 'UNKNOWN';
  bool _fallbackUsed = false;
  bool _paytmAuthenticated = false;
  String _brokerHealth = 'UNKNOWN';
  String _scannerHealth = 'UNKNOWN';
  int _httpStatus = 0;

  NetworkState get state => _state;
  String get activeUrl => _activeUrl;
  String get userSavedUrl => _userSavedUrl;
  String get lastWorkingUrl => _lastWorkingUrl;
  String get userTunnelUrl => _userTunnelUrl;
  String get discoverySource => _discoverySource;
  String get failureReason => _failureReason;
  int get latencyMs => _latencyMs;
  DateTime? get lastPingTime => _lastPingTime;
  String get pythonVersion => _pythonVersion;
  String get marketStatus => _marketStatus;
  String get serverVersion => _serverVersion;
  String get provider => _provider;
  String get providerHealth => _providerHealth;
  bool get fallbackUsed => _fallbackUsed;
  bool get paytmAuthenticated => _paytmAuthenticated;
  String get brokerHealth => _brokerHealth;
  String get scannerHealth => _scannerHealth;
  int get httpStatus => _httpStatus;

  void updateProviderTelemetry({
    String? provider,
    String? providerHealth,
    bool? fallbackUsed,
    bool? paytmAuthenticated,
    String? marketStatus,
  }) {
    if (provider != null && provider.trim().isNotEmpty) {
      _provider = provider.trim();
    }
    if (providerHealth != null && providerHealth.trim().isNotEmpty) {
      _providerHealth = providerHealth.trim();
    }
    if (fallbackUsed != null) {
      _fallbackUsed = fallbackUsed;
    }
    if (paytmAuthenticated != null) {
      _paytmAuthenticated = paytmAuthenticated;
    }
    if (marketStatus != null && marketStatus.trim().isNotEmpty) {
      _marketStatus = marketStatus.trim();
    }
  }

  String get serverType {
    final target = _activeUrl.toLowerCase();
    if (target.contains('127.0.0.1') || target.contains('192.168') || target.contains('10.0.2.2') || target.contains('localhost')) {
      return 'Local';
    }
    if (target.contains('loca.lt') || target.contains('ngrok') || target.contains('lhr.life')) {
      return 'Tunnel';
    }
    if (target.contains('onrender.com')) {
      return 'Render';
    }
    return 'Cloud';
  }

  String get baseUrl {
    if (QaConfig.isQaMode) {
      return QaConfig.validatedBaseUrl;
    }
    if (isProduction()) {
      return '$defaultProductionUrl/api/v1';
    }
    var target = _activeUrl.trim();
    if (target.startsWith('http://') || target.startsWith('https://')) {
      if (target.endsWith('/')) target = target.substring(0, target.length - 1);
      if (target.endsWith('/api/v1')) return target;
      return '$target/api/v1';
    }
    final isTunnel = target.contains('loca.lt') || target.contains('ngrok') || target.contains('onrender.com');
    final scheme = isTunnel ? 'https' : 'http';
    final portStr = isTunnel ? '' : ':$_port';
    return '$scheme://$target$portStr/api/v1';
  }

  Map<String, String> defaultHeaders({
    Map<String, String>? extraHeaders,
    String? targetUrl,
  }) {
    final headers = <String, String>{
      'User-Agent': 'FlutterApp',
      'Accept': 'application/json',
      'Bypass-Tunnel-Remainder': 'true',
    };
    if (extraHeaders != null) {
      headers.addAll(extraHeaders);
    }

    // Unconditionally remove all case-insensitive X-Admin-Token entries
    headers.removeWhere((k, _) => k.toLowerCase() == 'x-admin-token');

    // Strip every Authorization entry matching this instance's cached Admin Token
    final adminToken = _cachedAdminToken;
    if (adminToken != null && adminToken.isNotEmpty) {
      headers.removeWhere((k, v) =>
          k.toLowerCase() == 'authorization' &&
          isMatchingBearer(v, adminToken));
    }

    final effectiveTarget = targetUrl ??
        (QaConfig.isQaMode
            ? QaConfig.validatedBaseUrl
            : (isProduction() ? defaultProductionUrl : _activeUrl));
    if (QaConfig.isQaMode && !QaConfig.isApprovedLoopbackUrl(effectiveTarget)) {
      headers.removeWhere((k, _) => k.toLowerCase() == 'x-api-key');
      logEvent('WARNING', 'QA mode blocked non-loopback target: $effectiveTarget');
      return headers;
    }
    final isSecure = isSecureTransportTarget(effectiveTarget);

    if (!isSecure) {
      final hadKey = headers.keys.any((k) => k.toLowerCase() == 'x-api-key');
      final key = _cachedTradingKey;
      if (hadKey || (key != null && key.isNotEmpty)) {
        headers.removeWhere((k, _) => k.toLowerCase() == 'x-api-key');
        final targetHost = Uri.tryParse(effectiveTarget)?.host ?? effectiveTarget;
        logEvent('WARNING', 'Blocked trading credential transmission over insecure transport: $targetHost');
      }
      return headers;
    }

    final key = _cachedTradingKey;
    if (key != null && key.isNotEmpty) {
      final hasExplicitKey = headers.keys.any((k) => k.toLowerCase() == 'x-api-key');
      if (!hasExplicitKey) {
        headers['X-Api-Key'] = key;
      }
    }
    return headers;
  }

  /// Builds headers strictly for Category 2 Admin-only endpoints.
  /// Unconditionally removes all case-insensitive variants of:
  /// - X-Admin-Token
  /// - X-Api-Key
  /// - Authorization
  /// Injects the trusted cached Admin Token only if [targetUrl] matches an approved HTTPS origin.
  Map<String, String> adminHeaders({
    Map<String, String>? extraHeaders,
    String? targetUrl,
  }) {
    final headers = <String, String>{
      'User-Agent': 'FlutterApp',
      'Accept': 'application/json',
      'Bypass-Tunnel-Remainder': 'true',
    };

    if (extraHeaders != null) {
      headers.addAll(extraHeaders);
    }

    // Unconditionally purge all sensitive caller credentials (case-insensitive)
    headers.removeWhere((k, _) {
      final lower = k.toLowerCase();
      return lower == 'x-admin-token' ||
          lower == 'x-api-key' ||
          lower == 'authorization';
    });

    final effectiveTarget = targetUrl ?? (isProduction() ? defaultProductionUrl : _activeUrl);
    final isTrusted = isTrustedAdminTarget(effectiveTarget);

    final token = _cachedAdminToken;

    if (!isTrusted) {
      final targetHost = Uri.tryParse(effectiveTarget)?.host ?? effectiveTarget;
      logEvent('WARNING', 'Blocked admin credential transmission to untrusted target: $targetHost');
      return headers;
    }

    if (token != null && token.isNotEmpty) {
      headers['X-Admin-Token'] = token;
    }

    return headers;
  }

  /// Asynchronously reloads or clears the in-memory cached trading API key
  /// from OS platform secure storage via [TradingAuthManager].
  /// Never prints, logs, or exposes the credential value.
  Future<void> reloadTradingKey({TradingAuthManager? authManager}) async {
    try {
      final manager = authManager ?? TradingAuthManager.instance;
      final key = await manager.getTradingKey();
      _cachedTradingKey = (key != null && key.trim().isNotEmpty) ? key.trim() : null;
    } catch (_) {
      _cachedTradingKey = null;
    }
  }

  /// Synchronously clears the in-memory cached trading API key.
  void clearCachedTradingKey() {
    _cachedTradingKey = null;
  }

  /// Whether an in-memory trading API key is currently cached.
  bool get hasCachedTradingKey => _cachedTradingKey != null && _cachedTradingKey!.isNotEmpty;

  /// Visible for testing to directly set or reset the cached trading key in memory.
  @visibleForTesting
  void setCachedTradingKeyForTesting(String? key) {
    _cachedTradingKey = (key != null && key.trim().isNotEmpty) ? key.trim() : null;
  }

  /// Asynchronously reloads or clears the in-memory cached admin token
  /// from OS platform secure storage via [AdminAuthManager].
  /// Never prints, logs, or exposes the credential value.
  Future<void> reloadAdminToken({AdminAuthManager? authManager}) async {
    try {
      final manager = authManager ?? AdminAuthManager.instance;
      final token = await manager.getAdminToken();
      _cachedAdminToken = (token != null && token.trim().isNotEmpty) ? token.trim() : null;
    } catch (_) {
      _cachedAdminToken = null;
    }
  }

  /// Synchronously clears the in-memory cached admin token.
  void clearCachedAdminToken() {
    _cachedAdminToken = null;
  }

  /// Whether an in-memory admin token is currently cached.
  bool get hasCachedAdminToken => _cachedAdminToken != null && _cachedAdminToken!.isNotEmpty;

  /// Visible strictly for testing to set the cached admin token on this instance.
  /// Never exposed as a production API.
  @visibleForTesting
  void setCachedAdminTokenForTesting(String? token) {
    _cachedAdminToken = (token != null && token.trim().isNotEmpty) ? token.trim() : null;
  }

  /// Visible for testing to set the active URL directly.
  @visibleForTesting
  void setActiveUrlForTesting(String url) {
    _activeUrl = url;
  }

  /// Visible for testing to set the active environment directly.
  @visibleForTesting
  void setEnvForTesting(String env) {
    _env = env;
  }

  Future<void> init({TradingAuthManager? authManager, AdminAuthManager? adminAuthManager}) async {
    if (QaConfig.isQaMode) {
      final qaOrigin = QaConfig.validatedOrigin;
      _env = 'QA';
      _activeUrl = qaOrigin;
      _userSavedUrl = qaOrigin;
      _lastWorkingUrl = qaOrigin;
      _userTunnelUrl = '';
      _cachedTradingKey = QaConfig.validatedApiKey;
      _cachedAdminToken = null;
      _state = NetworkState.local;
      _discoverySource = 'QA Loopback';
      unawaited(startPlatformAwareDiscovery());
      return;
    }
    _state = NetworkState.connecting;
    final prefs = await SharedPreferences.getInstance();
    _userSavedUrl = prefs.getString(keyUserSavedUrl) ?? defaultProductionUrl;
    _lastWorkingUrl = prefs.getString(keyLastWorkingServer) ?? _userSavedUrl;
    _userTunnelUrl = prefs.getString(keyUserTunnelUrl) ?? '';
    _port = prefs.getString(keyPort) ?? '8000';
    _env = prefs.getString(keyEnv) ?? 'Production';
    _activeUrl = isProduction() ? defaultProductionUrl : _lastWorkingUrl;

    await reloadTradingKey(authManager: authManager);
    await reloadAdminToken(authManager: adminAuthManager);

    unawaited(startPlatformAwareDiscovery());
  }

  /// Builds ordered development discovery candidates for the current platform.
  /// Physical mobile targets never include desktop loopback `127.0.0.1`.
  List<Map<String, String>> buildDevelopmentCandidates({
    bool? isWeb,
    TargetPlatform? platform,
    bool isPhysicalDevice = true,
  }) {
    final web = isWeb ?? kIsWeb;
    final targetPlatform = platform ?? defaultTargetPlatform;
    final candidates = <Map<String, String>>[];

    if (web) {
      candidates.add({'url': 'http://localhost:8000', 'source': 'Web Localhost'});
      if (_userSavedUrl.isNotEmpty) {
        candidates.add({'url': _userSavedUrl, 'source': 'User Saved URL'});
      }
      for (final ip in localWifiCandidates) {
        candidates.add({'url': ip, 'source': 'Local Wi-Fi'});
      }
      candidates.add({'url': defaultRenderUrl, 'source': 'Render Cloud'});
      return candidates;
    }

    final isDesktop = targetPlatform == TargetPlatform.macOS ||
        targetPlatform == TargetPlatform.windows ||
        targetPlatform == TargetPlatform.linux;

    if (isDesktop) {
      for (final url in desktopLocalCandidates) {
        candidates.add({'url': url, 'source': 'Desktop Localhost'});
      }
    } else if (targetPlatform == TargetPlatform.android && !isPhysicalDevice) {
      candidates.add({'url': 'http://10.0.2.2:8000', 'source': 'Android Emulator'});
    } else if (targetPlatform == TargetPlatform.iOS && !isPhysicalDevice) {
      candidates.add({'url': 'http://localhost:8000', 'source': 'iOS Simulator'});
    }

    for (final ip in localWifiCandidates) {
      if (isPhysicalDevice && ip.contains('10.0.2.2')) continue;
      candidates.add({'url': ip, 'source': 'Local Backend'});
    }

    if (_userSavedUrl.isNotEmpty &&
        !candidates.any((c) => c['url'] == _userSavedUrl)) {
      candidates.add({'url': _userSavedUrl, 'source': 'User Saved URL'});
    }
    if (_lastWorkingUrl.isNotEmpty &&
        _lastWorkingUrl != _userSavedUrl &&
        !candidates.any((c) => c['url'] == _lastWorkingUrl)) {
      candidates.add({'url': _lastWorkingUrl, 'source': 'Last Working Server'});
    }
    if (_userTunnelUrl.isNotEmpty) {
      candidates.add({'url': _userTunnelUrl, 'source': 'User Tunnel'});
    }
    candidates.add({'url': defaultRenderUrl, 'source': 'Render Cloud'});
    return candidates;
  }

  /// Platform-Aware Startup Discovery Sequence (TASK 3 & TASK 9)
  Future<String> startPlatformAwareDiscovery({
    http.Client? client,
    bool? isWeb,
    TargetPlatform? platform,
    bool isPhysicalDevice = true,
    List<int>? retryDelaysMs,
  }) async {
    _state = NetworkState.discovering;
    _failureReason = 'None';

    if (QaConfig.isQaMode) {
      final qaOrigin = QaConfig.validatedOrigin;
      _activeUrl = qaOrigin;
      _discoverySource = 'QA Loopback';
      final isSuccess = await checkServerHealth(
        targetUrl: qaOrigin,
        sourceName: 'QA Loopback',
        client: client,
        retryDelaysMs: retryDelaysMs,
      );
      if (isSuccess) {
        _state = NetworkState.local;
      } else {
        _state = NetworkState.error;
        _failureReason = 'QA local backend unavailable.';
      }
      return qaOrigin;
    }

    if (isProduction()) {
      _activeUrl = defaultProductionUrl;
      _discoverySource = 'Production Cloud';
      final isSuccess = await checkServerHealth(
        targetUrl: defaultProductionUrl,
        sourceName: 'Production Cloud',
        client: client,
        retryDelaysMs: retryDelaysMs,
      );
      if (isSuccess) {
        _state = NetworkState.online;
        await _persistLastWorkingServer(defaultProductionUrl);
      } else {
        _state = NetworkState.error;
        _failureReason = 'Production server unavailable.';
      }
      return defaultProductionUrl;
    }

    final candidates = buildDevelopmentCandidates(
      isWeb: isWeb,
      platform: platform,
      isPhysicalDevice: isPhysicalDevice,
    );

    final tested = <String>{};
    for (final c in candidates) {
      final url = c['url']!.trim();
      final source = c['source']!;

      if (!isValidCandidateUrl(url) || tested.contains(url)) continue;
      tested.add(url);

      final isSuccess = await checkServerHealth(
        targetUrl: url,
        sourceName: source,
        client: client,
        retryDelaysMs: retryDelaysMs,
      );
      if (isSuccess) {
        _activeUrl = url;
        _discoverySource = source;
        await _persistLastWorkingServer(url);

        if (url.contains('192.168') ||
            url.contains('localhost') ||
            url.contains('10.0.2.2') ||
            url.contains('127.0.0.1')) {
          _state = NetworkState.local;
        } else if (url.contains('loca.lt') || url.contains('ngrok')) {
          _state = NetworkState.tunnel;
        } else if (url.contains('onrender.com')) {
          _state = NetworkState.render;
        } else {
          _state = NetworkState.online;
        }

        logEvent('INFO', 'Platform-aware discovery selected: $_activeUrl via $_discoverySource');
        return _activeUrl;
      }
    }

    _state = NetworkState.offline;
    _failureReason = 'All candidate backends unreachable';
    logEvent('WARNING', 'Platform-aware discovery completed with offline status');
    return _activeUrl;
  }

  /// Staged Non-Blocking Health Check (TASK 2 & TASK 7)
  Future<bool> checkServerHealth({
    String? targetUrl,
    String sourceName = 'Manual Check',
    http.Client? client,
    List<int>? retryDelaysMs,
  }) async {
    final checkUrl = targetUrl ?? _activeUrl;
    _state = NetworkState.checking;

    final healthUrl = _buildHealthUrl(checkUrl);
    final uri = Uri.tryParse(healthUrl);
    if (uri == null ||
        !uri.hasScheme ||
        (!uri.isScheme('http') && !uri.isScheme('https')) ||
        uri.host.trim().isEmpty) {
      _failureReason = 'Invalid health check URL: $checkUrl';
      logEvent('WARNING', _failureReason);
      return false;
    }

    final stages = retryDelaysMs ?? const [5000, 10000, 15000, 30000];

    for (int i = 0; i < stages.length; i++) {
      final timeoutMs = stages[i];
      final sw = Stopwatch()..start();

      try {
        final headers = defaultHeaders(targetUrl: checkUrl);
        final response = await (client != null
                ? client.get(uri, headers: headers)
                : http.get(uri, headers: headers))
            .timeout(Duration(milliseconds: timeoutMs));

        sw.stop();
        _httpStatus = response.statusCode;

        if (response.statusCode == 200) {
          _latencyMs = sw.elapsedMilliseconds;
          _lastPingTime = DateTime.now();

          try {
            final data = json.decode(response.body) as Map<String, dynamic>;
            _pythonVersion = data['python_version']?.toString() ?? 'Python 3.x';
            _marketStatus = data['market_status']?.toString() ?? 'UNKNOWN';
            _serverVersion = data['version']?.toString() ?? '1.0.0';
            _provider = data['provider']?.toString() ?? 'UNKNOWN';
            _providerHealth = data['provider_health']?.toString() ?? 'UNKNOWN';
            _fallbackUsed = data['fallback_used'] == true;
            _paytmAuthenticated = data['paytm_authenticated'] == true;
            _brokerHealth = data['broker_health']?.toString() ?? (_paytmAuthenticated ? 'CONNECTED' : 'REAUTH_REQUIRED');
            _scannerHealth = data['scanner_health']?.toString() ?? _providerHealth;
          } catch (_) {}

          return true;
        }
      } catch (e) {
        sw.stop();
        _failureReason = 'Attempt ${i + 1}/${stages.length} on $checkUrl failed: $e';
        logEvent('WARNING', _failureReason);
      }

      if (i < stages.length - 1 && retryDelaysMs == null) {
        await Future.delayed(Duration(milliseconds: (i + 1) * 1500));
      }
    }

    return false;
  }

  String _buildHealthUrl(String url) {
    var clean = url.trim();
    if (clean.startsWith('http://') || clean.startsWith('https://')) {
      if (clean.endsWith('/')) clean = clean.substring(0, clean.length - 1);
      if (clean.endsWith('/api/v1')) return '$clean/health';
      return '$clean/api/v1/health';
    }
    final isTunnel = clean.contains('loca.lt') || clean.contains('ngrok') || clean.contains('onrender.com');
    final scheme = isTunnel ? 'https' : 'http';
    final portStr = isTunnel ? '' : ':$_port';
    return '$scheme://$clean$portStr/api/v1/health';
  }

  Future<void> _persistLastWorkingServer(String url) async {
    _lastWorkingUrl = url;
    if (QaConfig.isQaMode) return;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(keyLastWorkingServer, url);
  }

  Future<void> saveUserSettings(String url, String p, String env) async {
    if (QaConfig.isQaMode) return;
    final cleanUrl = url.trim();
    _userSavedUrl = cleanUrl;
    _port = p.trim();
    _env = env.trim();

    if (cleanUrl.contains('loca.lt') || cleanUrl.contains('ngrok') || cleanUrl.contains('lhr.life')) {
      _userTunnelUrl = cleanUrl;
    }

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(keyUserSavedUrl, _userSavedUrl);
    await prefs.setString(keyUserTunnelUrl, _userTunnelUrl);
    await prefs.setString(keyPort, _port);
    await prefs.setString(keyEnv, _env);

    await startPlatformAwareDiscovery();
  }

  /// Diagnostic Diagnostic Collector (TASK 8)
  Future<Map<String, dynamic>> runFullDiagnostics() async {
    final healthUrl = _buildHealthUrl(_activeUrl);
    final sw = Stopwatch()..start();
    final diag = <String, String>{
      'DNS': 'UNKNOWN',
      'Socket': 'UNKNOWN',
      'SSL': 'UNKNOWN',
      'Timeout': 'UNKNOWN',
      'HTTP': 'UNKNOWN',
      'JSON Parse': 'UNKNOWN',
      'Health Endpoint': 'UNKNOWN',
      'Scanner Endpoint': 'UNKNOWN',
      'Broker Endpoint': 'UNKNOWN',
    };

    try {
      final uri = Uri.parse(healthUrl);
      diag['DNS'] = 'PASS';
      diag['SSL'] = uri.isScheme('https') ? 'PASS' : 'N/A';

      final response = await http.get(uri, headers: defaultHeaders(targetUrl: healthUrl)).timeout(const Duration(seconds: 15));
      sw.stop();

      diag['Socket'] = 'PASS';
      diag['Timeout'] = 'PASS';
      diag['HTTP'] = 'HTTP ${response.statusCode}';

      if (response.statusCode == 200) {
        diag['Health Endpoint'] = 'PASS (200 OK)';
        final data = json.decode(response.body) as Map<String, dynamic>;
        diag['JSON Parse'] = 'PASS';

        final scannerUrl = '$baseUrl/scanner/swing';
        try {
          final sResp = await http.get(Uri.parse(scannerUrl), headers: defaultHeaders(targetUrl: scannerUrl)).timeout(const Duration(seconds: 10));
          diag['Scanner Endpoint'] = sResp.statusCode == 200 ? 'PASS (200 OK)' : 'FAIL (${sResp.statusCode})';
        } catch (se) {
          diag['Scanner Endpoint'] = 'FAIL ($se)';
        }

        final isPaytmAuth = data['paytm_authenticated'] == true;
        final brokerHealthVal = data['broker_health']?.toString() ?? (isPaytmAuth ? 'CONNECTED' : 'REAUTH_REQUIRED');
        diag['Broker Endpoint'] = isPaytmAuth
            ? 'PASS (Paytm OAuth2 Active)'
            : 'FAIL ($brokerHealthVal • Paytm Unauthenticated)';

        return {
          'currentUrl': healthUrl,
          'serverType': serverType,
          'latencyMs': sw.elapsedMilliseconds,
          'httpStatus': response.statusCode,
          'pythonVersion': data['python_version'] ?? _pythonVersion,
          'marketStatus': data['market_status'] ?? _marketStatus,
          'lastWorkingUrl': _lastWorkingUrl,
          'discoverySource': _discoverySource,
          'failureReason': 'None',
          'diagnostics': diag,
        };
      }
    } catch (e) {
      sw.stop();
      diag['Socket'] = 'FAIL';
      diag['Timeout'] = e.toString().contains('Timeout') ? 'FAIL (Timed Out)' : 'PASS';
      diag['Health Endpoint'] = 'FAIL ($e)';
    }

    return {
      'currentUrl': healthUrl,
      'serverType': serverType,
      'latencyMs': sw.elapsedMilliseconds,
      'httpStatus': 0,
      'pythonVersion': 'N/A',
      'marketStatus': 'UNKNOWN',
      'lastWorkingUrl': _lastWorkingUrl,
      'discoverySource': _discoverySource,
      'failureReason': _failureReason,
      'diagnostics': diag,
    };
  }

  void logEvent(String level, String msg) {
    final now = DateTime.now().toIso8601String();
    debugPrint('[$now] [$level] [NetworkManager] $msg');
  }
}
