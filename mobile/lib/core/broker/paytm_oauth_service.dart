import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';
import '../config/qa_config.dart';
import '../network/api_config.dart';
import '../network/network_manager.dart';

enum PaytmOAuthPhase {
  notConnected,
  loginPending,
  connectedAndVerified,
  authenticatedMissingClientId,
  loginFailed,
}

typedef PaytmUrlLauncher = Future<bool> Function(Uri uri);
typedef PaytmHeadersProvider = Future<Map<String, String>> Function(String targetUrl);
typedef PaytmBaseUrlProvider = String Function();
typedef PaytmClock = DateTime Function();

class PaytmOAuthService extends ChangeNotifier {
  static final PaytmOAuthService _instance = PaytmOAuthService._internal();
  static PaytmOAuthService get instance => _instance;

  static const String officialPaytmLoginHost = 'login.paytmmoney.com';
  static const Duration defaultPollInterval = Duration(seconds: 5);
  static const int defaultExpirySeconds = 600;

  final http.Client _httpClient;
  final PaytmUrlLauncher _urlLauncher;
  final PaytmHeadersProvider _headersProvider;
  final PaytmBaseUrlProvider _baseUrlProvider;
  final PaytmClock _clock;

  PaytmOAuthPhase _phase = PaytmOAuthPhase.notConnected;
  String? _transactionId;
  DateTime? _expiresAt;
  String _userMessage = 'Not connected to Paytm Money.';
  bool _isStarting = false;
  bool _isCheckingStatus = false;
  bool _lastCheckHadNetworkError = false;

  PaytmOAuthService._internal()
      : _httpClient = http.Client(),
        _urlLauncher = ((uri) => launchUrl(uri, mode: LaunchMode.externalApplication)),
        _headersProvider = _defaultHeadersProvider,
        _baseUrlProvider = (() => ApiConfig.baseUrl),
        _clock = DateTime.now;

  @visibleForTesting
  PaytmOAuthService.testing({
    required http.Client httpClient,
    required PaytmUrlLauncher urlLauncher,
    required PaytmHeadersProvider headersProvider,
    required PaytmBaseUrlProvider baseUrlProvider,
    PaytmClock? clock,
  // ignore: prefer_initializing_formals
  })  : _httpClient = httpClient,
        // ignore: prefer_initializing_formals
        _urlLauncher = urlLauncher,
        // ignore: prefer_initializing_formals
        _headersProvider = headersProvider,
        // ignore: prefer_initializing_formals
        _baseUrlProvider = baseUrlProvider,
        _clock = clock ?? DateTime.now;

  static Future<Map<String, String>> _defaultHeadersProvider(String targetUrl) async {
    if (!NetworkManager.instance.hasCachedTradingKey) {
      await NetworkManager.instance.reloadTradingKey();
    }
    return NetworkManager.instance.defaultHeaders(targetUrl: targetUrl);
  }

  PaytmOAuthPhase get phase => _phase;
  String? get transactionId => _transactionId;
  DateTime? get expiresAt => _expiresAt;
  String get userMessage => _userMessage;
  bool get isStarting => _isStarting;
  bool get isCheckingStatus => _isCheckingStatus;
  bool get lastCheckHadNetworkError => _lastCheckHadNetworkError;
  bool get isPending => _phase == PaytmOAuthPhase.loginPending;

  bool get isRealConnectedAndVerified =>
      _phase == PaytmOAuthPhase.connectedAndVerified;

  String get statusLabel {
    switch (_phase) {
      case PaytmOAuthPhase.notConnected:
        return 'Not Connected';
      case PaytmOAuthPhase.loginPending:
        return 'Login Pending';
      case PaytmOAuthPhase.connectedAndVerified:
        return 'Connected and Verified';
      case PaytmOAuthPhase.authenticatedMissingClientId:
        return 'Authenticated — Client ID Configuration Required';
      case PaytmOAuthPhase.loginFailed:
        return 'Login Failed';
    }
  }

  /// Validates that [rawUrl] is an HTTPS URL pointing strictly to login.paytmmoney.com.
  static Uri? validateLoginUrl(String? rawUrl) {
    if (rawUrl == null) return null;
    final trimmed = rawUrl.trim();
    if (trimmed.isEmpty) return null;

    final uri = Uri.tryParse(trimmed);
    if (uri == null || !uri.hasScheme) return null;
    if (uri.scheme.toLowerCase() != 'https') return null;
    if (uri.userInfo.isNotEmpty) return null;
    if (uri.host.toLowerCase() != officialPaytmLoginHost) return null;
    if (uri.path.isEmpty) return null;
    return uri;
  }

  static bool _hasTradingAuthHeader(Map<String, String> headers) {
    return headers.entries.any(
      (e) {
        final key = e.key.toLowerCase();
        return (key == 'x-api-key' || key == 'authorization') &&
            e.value.trim().isNotEmpty;
      },
    );
  }

  String _normalizedBaseUrl() {
    final raw = _baseUrlProvider().trim();
    return raw.replaceAll(RegExp(r'/+$'), '');
  }

  /// Builds an OAuth endpoint [Uri] from [baseUrl] without duplicating `/api/v1`.
  static Uri buildOAuthEndpointUri({
    required String baseUrl,
    required String relativeEndpoint,
    Map<String, String>? queryParameters,
  }) {
    final normalizedBase = baseUrl.trim().replaceAll(RegExp(r'/+$'), '');
    final cleanRelative = relativeEndpoint.startsWith('/')
        ? relativeEndpoint
        : '/$relativeEndpoint';
    final prefix = normalizedBase.endsWith('/api/v1')
        ? normalizedBase
        : '$normalizedBase/api/v1';
    final uri = Uri.parse('$prefix$cleanRelative');
    if (queryParameters != null && queryParameters.isNotEmpty) {
      return uri.replace(queryParameters: queryParameters);
    }
    return uri;
  }

  Future<bool> startOAuth() async {
    if (QaConfig.isQaMode) {
      _setFailure('Paytm OAuth is disabled in QA mode.');
      return false;
    }
    if (_isStarting) {
      return false;
    }

    _isStarting = true;
    _lastCheckHadNetworkError = false;
    notifyListeners();

    try {
      final base = _normalizedBaseUrl();
      if (base.isEmpty) {
        _setFailure('Backend server URL is not configured.');
        return false;
      }

      final startUri = buildOAuthEndpointUri(
        baseUrl: base,
        relativeEndpoint: '/brokers/paytm/oauth/start',
      );
      final headers = await _headersProvider(startUri.toString());
      if (!_hasTradingAuthHeader(headers)) {
        _setFailure('RAHUUL_RADAR API key is missing. Please sign in first.');
        return false;
      }

      final response = await _httpClient
          .post(startUri, headers: headers)
          .timeout(const Duration(seconds: 20));

      if (response.statusCode == 401 || response.statusCode == 403) {
        _setFailure('RAHUUL_RADAR API authentication failed (${response.statusCode}).');
        return false;
      }
      if (response.statusCode < 200 || response.statusCode >= 300) {
        _setFailure('Unable to start Paytm login (HTTP ${response.statusCode}).');
        return false;
      }

      final dynamic decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        _setFailure('Unexpected response from OAuth start endpoint.');
        return false;
      }

      final txId = (decoded['transaction_id'] ?? '').toString().trim();
      final loginUrlRaw = decoded['login_url']?.toString();
      final verifiedUri = validateLoginUrl(loginUrlRaw);

      if (txId.isEmpty || verifiedUri == null) {
        _setFailure('Invalid Paytm login URL or transaction received from server.');
        return false;
      }

      final parsedExpiry = _parseExpiry(
        expiresAtRaw: decoded['expires_at']?.toString(),
        expiresInSecondsRaw: decoded['expires_in_seconds'],
      );

      bool launched = false;
      try {
        launched = await _urlLauncher(verifiedUri);
      } catch (_) {
        launched = false;
      }

      if (!launched) {
        _setFailure('Could not open external browser for Paytm Money login.');
        return false;
      }

      _transactionId = txId;
      _expiresAt = parsedExpiry;
      _phase = PaytmOAuthPhase.loginPending;
      _userMessage = 'Complete login and OTP in Paytm Money, then return here.';
      return true;
    } on TimeoutException {
      _setFailure('Timed out connecting to RAHUUL_RADAR backend.');
      return false;
    } catch (_) {
      _setFailure('Unable to reach RAHUUL_RADAR backend.');
      return false;
    } finally {
      _isStarting = false;
      notifyListeners();
    }
  }

  Future<void> checkStatus() async {
    if (QaConfig.isQaMode) {
      return;
    }
    final txId = _transactionId;
    if (txId == null || txId.isEmpty || _isCheckingStatus) {
      return;
    }

    if (_expiresAt != null && _clock().isAfter(_expiresAt!)) {
      _phase = PaytmOAuthPhase.loginFailed;
      _userMessage = 'OAuth session expired. Please tap Login with Paytm Money again.';
      _lastCheckHadNetworkError = false;
      notifyListeners();
      return;
    }

    _isCheckingStatus = true;
    notifyListeners();

    try {
      final base = _normalizedBaseUrl();
      if (base.isEmpty) {
        _lastCheckHadNetworkError = true;
        _userMessage = 'Backend URL unavailable. Tap Check Status to retry.';
        return;
      }

      final statusUri = buildOAuthEndpointUri(
        baseUrl: base,
        relativeEndpoint: '/brokers/paytm/oauth/status',
        queryParameters: {'transaction_id': txId},
      );
      final headers = await _headersProvider(statusUri.toString());
      if (!_hasTradingAuthHeader(headers)) {
        _phase = PaytmOAuthPhase.loginFailed;
        _lastCheckHadNetworkError = false;
        _userMessage = 'RAHUUL_RADAR API key is missing. Please sign in first.';
        return;
      }

      final response = await _httpClient
          .get(statusUri, headers: headers)
          .timeout(const Duration(seconds: 15));

      _lastCheckHadNetworkError = false;

      if (response.statusCode == 401 || response.statusCode == 403) {
        _phase = PaytmOAuthPhase.loginFailed;
        _userMessage = 'RAHUUL_RADAR API authentication failed (${response.statusCode}).';
        return;
      }

      if (response.statusCode == 404) {
        _phase = PaytmOAuthPhase.loginFailed;
        _userMessage = 'OAuth session expired or not found. Please start login again.';
        return;
      }

      if (response.statusCode < 200 || response.statusCode >= 300) {
        _userMessage = 'Status check returned HTTP ${response.statusCode}. Retrying...';
        return;
      }

      final dynamic decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        _userMessage = 'Unexpected status response from backend.';
        return;
      }

      final status = (decoded['status'] ?? '').toString().trim().toUpperCase();
      final isConnected = decoded['is_connected'] == true;
      final hasExpectedClientId = decoded['has_expected_client_id'] == true;
      final backendMessage = (decoded['message'] ?? '').toString().trim();

      if (decoded['expires_at'] != null) {
        final updatedExpiry = DateTime.tryParse(decoded['expires_at'].toString());
        if (updatedExpiry != null) {
          _expiresAt = updatedExpiry;
        }
      }

      if (status == 'COMPLETED' && isConnected) {
        if (hasExpectedClientId) {
          _phase = PaytmOAuthPhase.connectedAndVerified;
          _userMessage = 'Paytm Money connected and verified.';
        } else {
          _phase = PaytmOAuthPhase.authenticatedMissingClientId;
          _userMessage =
              'Paytm session authenticated, but Client ID is not configured.';
        }
      } else if (status == 'FAILED') {
        _phase = PaytmOAuthPhase.loginFailed;
        _userMessage = backendMessage.isNotEmpty
            ? backendMessage
            : 'Paytm Money login failed. Please try again.';
      } else {
        _phase = PaytmOAuthPhase.loginPending;
        _userMessage = 'Waiting for Paytm Money OTP completion...';
      }
    } catch (_) {
      // Preserve pending transaction across temporary network interruptions.
      _lastCheckHadNetworkError = true;
      if (_phase == PaytmOAuthPhase.loginPending) {
        _userMessage =
            'Network interruption while checking status. Tap Check Status or wait for retry.';
      }
    } finally {
      _isCheckingStatus = false;
      notifyListeners();
    }
  }

  DateTime _parseExpiry({String? expiresAtRaw, dynamic expiresInSecondsRaw}) {
    if (expiresAtRaw != null && expiresAtRaw.trim().isNotEmpty) {
      final parsed = DateTime.tryParse(expiresAtRaw.trim());
      if (parsed != null) return parsed;
    }
    final secs = expiresInSecondsRaw is num
        ? expiresInSecondsRaw.toInt()
        : int.tryParse(expiresInSecondsRaw?.toString() ?? '') ?? defaultExpirySeconds;
    return _clock().add(Duration(seconds: secs > 0 ? secs : defaultExpirySeconds));
  }

  void _setFailure(String message) {
    _phase = PaytmOAuthPhase.loginFailed;
    _userMessage = message;
  }

  @visibleForTesting
  void resetForTesting() {
    _phase = PaytmOAuthPhase.notConnected;
    _transactionId = null;
    _expiresAt = null;
    _userMessage = 'Not connected to Paytm Money.';
    _isStarting = false;
    _isCheckingStatus = false;
    _lastCheckHadNetworkError = false;
    notifyListeners();
  }
}
