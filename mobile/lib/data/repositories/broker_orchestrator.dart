// ignore_for_file: prefer_initializing_formals
import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/broker/paytm_oauth_service.dart';
import '../../core/network/api_config.dart';
import '../../core/network/network_manager.dart';
import '../models/broker_connector_model.dart';

enum BrokerDataFetchState {
  initial,
  loading,
  loaded,
  empty,
  authRequired,
  error,
  unavailable,
}

class LiveBrokerStatus {
  final String name;
  final String displayName;
  final bool connected;
  final bool authenticated;
  final String health;
  final List<String> supportedFeatures;
  final double? lastRefresh;
  final String? tokenExpiresAt;
  final String? maskedAccountId;
  final bool supportsFunds;

  const LiveBrokerStatus({
    required this.name,
    required this.displayName,
    required this.connected,
    required this.authenticated,
    required this.health,
    required this.supportedFeatures,
    this.lastRefresh,
    this.tokenExpiresAt,
    this.maskedAccountId,
    this.supportsFunds = false,
  });
}

class BrokerFundsResponseModel {
  final String status;
  final bool available;
  final String? provider;
  final double? availableCash;
  final double? usedMargin;
  final double? availableMargin;
  final double? buyingPower;
  final String currency;
  final double? asOf;
  final String? reasonCode;
  final String? message;

  const BrokerFundsResponseModel({
    required this.status,
    required this.available,
    this.provider,
    this.availableCash,
    this.usedMargin,
    this.availableMargin,
    this.buyingPower,
    this.currency = 'INR',
    this.asOf,
    this.reasonCode,
    this.message,
  });

  static double? _parseNullableDouble(dynamic raw) {
    if (raw == null || raw is bool) return null;
    if (raw is num) {
      final v = raw.toDouble();
      return v.isFinite ? v : null;
    }
    if (raw is String) {
      final v = double.tryParse(raw.trim());
      return (v != null && v.isFinite) ? v : null;
    }
    return null;
  }

  factory BrokerFundsResponseModel.fromJson(Map<String, dynamic> json) {
    final rawStatus = (json['status'] ?? 'UNAVAILABLE')
        .toString()
        .trim()
        .toUpperCase();
    final rawProvider = json['provider']?.toString().trim();
    final rawReason = json['reason_code']?.toString().trim();
    final rawMsg = json['message']?.toString().trim();
    final rawCurr = json['currency']?.toString().trim();
    return BrokerFundsResponseModel(
      status: rawStatus.isNotEmpty ? rawStatus : 'UNAVAILABLE',
      available: json['available'] == true,
      provider: (rawProvider != null && rawProvider.isNotEmpty)
          ? rawProvider
          : null,
      availableCash: _parseNullableDouble(json['available_cash']),
      usedMargin: _parseNullableDouble(json['used_margin']),
      availableMargin: _parseNullableDouble(json['available_margin']),
      buyingPower: _parseNullableDouble(json['buying_power']),
      currency: (rawCurr != null && rawCurr.isNotEmpty) ? rawCurr : 'INR',
      asOf: _parseNullableDouble(json['as_of']),
      reasonCode: (rawReason != null && rawReason.isNotEmpty)
          ? rawReason
          : null,
      message: (rawMsg != null && rawMsg.isNotEmpty) ? rawMsg : null,
    );
  }
}

class BrokerOrchestrator extends ChangeNotifier {
  static final BrokerOrchestrator _instance = BrokerOrchestrator._internal();
  factory BrokerOrchestrator() => _instance;

  final http.Client _httpClient;
  final PaytmHeadersProvider _headersProvider;
  final PaytmBaseUrlProvider _baseUrlProvider;

  BrokerOrchestrator._internal()
    : _httpClient = http.Client(),
      _headersProvider = _defaultHeadersProvider,
      _baseUrlProvider = (() => ApiConfig.baseUrl);

  @visibleForTesting
  BrokerOrchestrator.testing({
    required http.Client httpClient,
    required PaytmHeadersProvider headersProvider,
    required PaytmBaseUrlProvider baseUrlProvider,
  }) : _httpClient = httpClient,
       _headersProvider = headersProvider,
       _baseUrlProvider = baseUrlProvider;

  static Future<Map<String, String>> _defaultHeadersProvider(
    String targetUrl,
  ) async {
    if (!NetworkManager.instance.hasCachedTradingKey) {
      await NetworkManager.instance.reloadTradingKey();
    }
    return NetworkManager.instance.defaultHeaders(targetUrl: targetUrl);
  }

  BrokerType _activeBroker = BrokerType.paytmMoney;
  BrokerType? _secondaryBroker;
  String? _secondaryBrokerStatus;
  String? _activeTokenExpiresAt;
  String? _activeMaskedAccountId;

  String? _activeBrokerName;
  List<LiveBrokerStatus> _liveBrokers = const [];
  List<BrokerInfoModel> _brokers = const [];
  List<BrokerAuditLogModel> _auditLogs = const [];

  BrokerDataFetchState _brokersState = BrokerDataFetchState.initial;
  String? _brokersError;
  int? _lastLatencyMs;

  BrokerDataFetchState _auditLogsState = BrokerDataFetchState.initial;
  String? _auditLogsError;
  double? _auditLogsTimestamp;

  BrokerDataFetchState _fundsState = BrokerDataFetchState.initial;
  String? _fundsError;
  BrokerFundsResponseModel? _fundsResponse;

  BrokerType get activeBroker => _activeBroker;
  BrokerType? get secondaryBroker => _secondaryBroker;
  String? get secondaryBrokerStatus => _secondaryBrokerStatus;
  String? get activeTokenExpiresAt => _activeTokenExpiresAt;
  String? get activeMaskedAccountId => _activeMaskedAccountId;
  String? get activeBrokerName => _activeBrokerName;
  List<LiveBrokerStatus> get liveBrokers => List.unmodifiable(_liveBrokers);
  BrokerDataFetchState get brokersState => _brokersState;
  String? get brokersError => _brokersError;
  int? get lastLatencyMs => _lastLatencyMs;
  BrokerDataFetchState get auditLogsState => _auditLogsState;
  String? get auditLogsError => _auditLogsError;
  double? get auditLogsTimestamp => _auditLogsTimestamp;
  BrokerDataFetchState get fundsState => _fundsState;
  String? get fundsError => _fundsError;
  BrokerFundsResponseModel? get fundsResponse => _fundsResponse;

  /// Returns live-fetched broker connectors, or an explicit unverified/disconnected
  /// placeholder list before the first fetch completes (never hardcoded CONNECTED/ONLINE).
  List<BrokerInfoModel> getAvailableBrokers() {
    if (_brokers.isNotEmpty) {
      return List.unmodifiable(_brokers);
    }
    return const [
      BrokerInfoModel(
        type: BrokerType.paytmMoney,
        name: 'Paytm Money',
        logoUrl: 'assets/brokers/paytm.png',
        isActive: false,
        isDefault: true,
        status: BrokerConnectionStatus.disconnected,
        apiHealth: 'UNAVAILABLE',
        latencyMs: 0,
        tokenExpiry: 'Expiry Unavailable',
        lastSync: 'Unavailable',
      ),
    ];
  }

  List<BrokerAuditLogModel> getAuditLogs() => List.unmodifiable(_auditLogs);

  Future<void> fetchBrokersStatus() async {
    _brokersState = BrokerDataFetchState.loading;
    _brokersError = null;
    notifyListeners();

    final base = _baseUrlProvider().trim();
    if (base.isEmpty) {
      _liveBrokers = const [];
      _brokers = const [];
      _brokersState = BrokerDataFetchState.unavailable;
      _brokersError = 'Backend URL is not configured.';
      notifyListeners();
      return;
    }

    final sw = Stopwatch()..start();
    try {
      final uri = PaytmOAuthService.buildOAuthEndpointUri(
        baseUrl: base,
        relativeEndpoint: '/brokers',
      );
      final headers = await _headersProvider(uri.toString());
      final response = await _httpClient
          .get(uri, headers: headers)
          .timeout(const Duration(seconds: 15));
      sw.stop();

      if (response.statusCode == 401 || response.statusCode == 403) {
        _liveBrokers = const [];
        _brokers = const [];
        _brokersState = BrokerDataFetchState.authRequired;
        _brokersError =
            'Authentication required (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      if (response.statusCode < 200 || response.statusCode >= 300) {
        _liveBrokers = const [];
        _brokers = const [];
        _brokersState = BrokerDataFetchState.error;
        _brokersError =
            'Failed to fetch brokers (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      final dynamic decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        _liveBrokers = const [];
        _brokers = const [];
        _brokersState = BrokerDataFetchState.error;
        _brokersError = 'Unexpected response format from /brokers.';
        notifyListeners();
        return;
      }

      _lastLatencyMs = sw.elapsedMilliseconds;
      final rawActive = decoded['activeBroker']?.toString().trim();
      _activeBrokerName = (rawActive != null && rawActive.isNotEmpty)
          ? rawActive
          : null;
      if (_activeBrokerName != null) {
        _activeBroker = _mapBrokerType(_activeBrokerName!);
      }
      final rawTokenExp = decoded['token_expires_at']?.toString().trim();
      _activeTokenExpiresAt = (rawTokenExp != null && rawTokenExp.isNotEmpty)
          ? rawTokenExp
          : null;
      final rawMaskedId = decoded['masked_account_id']?.toString().trim();
      _activeMaskedAccountId = (rawMaskedId != null && rawMaskedId.isNotEmpty)
          ? rawMaskedId
          : null;
      final rawSecondary = decoded['secondary_broker']?.toString().trim();
      if (rawSecondary == null ||
          rawSecondary.isEmpty ||
          rawSecondary.toUpperCase() == 'NOT_CONFIGURED') {
        _secondaryBroker = null;
        _secondaryBrokerStatus = 'NOT_CONFIGURED';
      } else {
        _secondaryBroker = _mapBrokerType(rawSecondary);
        _secondaryBrokerStatus = rawSecondary;
      }

      final rawList = decoded['availableBrokers'];
      if (rawList is! List || rawList.isEmpty) {
        _liveBrokers = const [];
        _brokers = const [];
        _brokersState = BrokerDataFetchState.empty;
        notifyListeners();
        return;
      }

      final parsedLive = <LiveBrokerStatus>[];
      final parsedModels = <BrokerInfoModel>[];

      for (final item in rawList) {
        if (item is! Map) continue;
        final map = Map<String, dynamic>.from(item);
        final name = (map['name'] ?? '').toString().trim();
        final displayName = (map['displayName'] ?? name).toString().trim();
        final connected = map['connected'] == true;
        final authenticated = map['authenticated'] == true;
        final rawHealth = map['health']?.toString().trim();
        final health = (rawHealth != null && rawHealth.isNotEmpty)
            ? rawHealth
            : 'UNAVAILABLE';
        final features = map['supportedFeatures'] is List
            ? (map['supportedFeatures'] as List)
                  .map((e) => e.toString())
                  .toList()
            : const <String>[];
        final lastRefreshRaw = map['lastRefresh'];
        final lastRefresh = lastRefreshRaw is num
            ? lastRefreshRaw.toDouble()
            : null;
        final rawItemExpiry = map['token_expires_at']?.toString().trim();
        final itemExpiry = (rawItemExpiry != null && rawItemExpiry.isNotEmpty)
            ? rawItemExpiry
            : null;
        final rawItemMasked = map['masked_account_id']?.toString().trim();
        final itemMasked = (rawItemMasked != null && rawItemMasked.isNotEmpty)
            ? rawItemMasked
            : null;
        final supportsFunds = map['supports_funds'] == true;

        final liveItem = LiveBrokerStatus(
          name: name,
          displayName: displayName.isNotEmpty ? displayName : 'Unknown Broker',
          connected: connected,
          authenticated: authenticated,
          health: health,
          supportedFeatures: features,
          lastRefresh: lastRefresh,
          tokenExpiresAt: itemExpiry,
          maskedAccountId: itemMasked,
          supportsFunds: supportsFunds,
        );
        parsedLive.add(liveItem);

        final type = _mapBrokerType(name);
        final isActiveEntry =
            _activeBrokerName != null &&
            name.toLowerCase() == _activeBrokerName!.toLowerCase();

        final BrokerConnectionStatus connStatus;
        if (connected && authenticated) {
          connStatus = BrokerConnectionStatus.connected;
        } else if (connected || health.toUpperCase() == 'DEGRADED') {
          connStatus = BrokerConnectionStatus.degraded;
        } else {
          connStatus = BrokerConnectionStatus.disconnected;
        }

        parsedModels.add(
          BrokerInfoModel(
            type: type,
            name: liveItem.displayName,
            logoUrl: 'assets/brokers/${type.name}.png',
            isActive: connected && authenticated,
            isDefault: isActiveEntry,
            status: connStatus,
            apiHealth: health,
            latencyMs: _lastLatencyMs ?? 0,
            tokenExpiry: itemExpiry ?? 'Expiry Unavailable',
            lastSync: lastRefresh != null
                ? _formatEpoch(lastRefresh)
                : 'Unavailable',
          ),
        );
      }

      _liveBrokers = parsedLive;
      _brokers = parsedModels;
      _brokersState = parsedLive.isEmpty
          ? BrokerDataFetchState.empty
          : BrokerDataFetchState.loaded;
    } on TimeoutException {
      _liveBrokers = const [];
      _brokers = const [];
      _brokersState = BrokerDataFetchState.error;
      _brokersError = 'Timed out fetching broker status.';
    } catch (_) {
      _liveBrokers = const [];
      _brokers = const [];
      _brokersState = BrokerDataFetchState.error;
      _brokersError = 'Unable to reach broker status endpoint.';
    } finally {
      notifyListeners();
    }
  }

  Future<void> fetchBrokerFunds() async {
    _fundsState = BrokerDataFetchState.loading;
    _fundsError = null;
    _fundsResponse = null;
    notifyListeners();

    final base = _baseUrlProvider().trim();
    if (base.isEmpty) {
      _fundsResponse = null;
      _fundsState = BrokerDataFetchState.unavailable;
      _fundsError = 'Backend URL is not configured.';
      notifyListeners();
      return;
    }

    try {
      final uri = PaytmOAuthService.buildOAuthEndpointUri(
        baseUrl: base,
        relativeEndpoint: '/brokers/funds',
      );
      final headers = await _headersProvider(uri.toString());
      final response = await _httpClient
          .get(uri, headers: headers)
          .timeout(const Duration(seconds: 15));

      if (response.statusCode == 401 || response.statusCode == 403) {
        _fundsResponse = null;
        _fundsState = BrokerDataFetchState.authRequired;
        _fundsError = 'Authentication required (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      if (response.statusCode < 200 || response.statusCode >= 300) {
        _fundsResponse = null;
        _fundsState = BrokerDataFetchState.error;
        _fundsError =
            'Failed to fetch broker funds (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      final dynamic decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        _fundsResponse = null;
        _fundsState = BrokerDataFetchState.error;
        _fundsError = 'Unexpected response format from /brokers/funds.';
        notifyListeners();
        return;
      }

      final parsed = BrokerFundsResponseModel.fromJson(decoded);
      _fundsResponse = parsed;
      if (parsed.status == 'UNAUTHENTICATED') {
        _fundsState = BrokerDataFetchState.authRequired;
        _fundsError = parsed.message;
      } else if (parsed.status == 'UNSUPPORTED' ||
          parsed.status == 'UNAVAILABLE') {
        _fundsState = BrokerDataFetchState.unavailable;
        _fundsError = parsed.message;
      } else if (parsed.status == 'ERROR') {
        _fundsState = BrokerDataFetchState.error;
        _fundsError = parsed.message;
      } else {
        _fundsState = BrokerDataFetchState.loaded;
      }
    } on TimeoutException {
      _fundsResponse = null;
      _fundsState = BrokerDataFetchState.error;
      _fundsError = 'Timed out fetching broker funds.';
    } catch (_) {
      _fundsResponse = null;
      _fundsState = BrokerDataFetchState.error;
      _fundsError = 'Unable to reach broker funds endpoint.';
    } finally {
      notifyListeners();
    }
  }

  Future<void> fetchAuditLogs({int limit = 50}) async {
    _auditLogsState = BrokerDataFetchState.loading;
    _auditLogsError = null;
    notifyListeners();

    final base = _baseUrlProvider().trim();
    if (base.isEmpty) {
      _auditLogs = const [];
      _auditLogsState = BrokerDataFetchState.unavailable;
      _auditLogsError = 'Backend URL is not configured.';
      notifyListeners();
      return;
    }

    try {
      final uri = PaytmOAuthService.buildOAuthEndpointUri(
        baseUrl: base,
        relativeEndpoint: '/orders/audit-log',
        queryParameters: {'limit': '$limit'},
      );
      final headers = await _headersProvider(uri.toString());
      final response = await _httpClient
          .get(uri, headers: headers)
          .timeout(const Duration(seconds: 15));

      if (response.statusCode == 401 || response.statusCode == 403) {
        _auditLogs = const [];
        _auditLogsState = BrokerDataFetchState.authRequired;
        _auditLogsError =
            'Authentication required (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      if (response.statusCode < 200 || response.statusCode >= 300) {
        _auditLogs = const [];
        _auditLogsState = BrokerDataFetchState.error;
        _auditLogsError =
            'Failed to fetch audit logs (HTTP ${response.statusCode}).';
        notifyListeners();
        return;
      }

      final dynamic decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        _auditLogs = const [];
        _auditLogsState = BrokerDataFetchState.error;
        _auditLogsError = 'Unexpected response format from /orders/audit-log.';
        notifyListeners();
        return;
      }

      final tsRaw = decoded['timestamp'];
      _auditLogsTimestamp = tsRaw is num ? tsRaw.toDouble() : null;

      final rawLogs = decoded['audit_logs'];
      if (rawLogs is! List || rawLogs.isEmpty) {
        _auditLogs = const [];
        _auditLogsState = BrokerDataFetchState.empty;
        notifyListeners();
        return;
      }

      final parsed = <BrokerAuditLogModel>[];
      for (final item in rawLogs) {
        if (item is! Map) continue;
        final map = Map<String, dynamic>.from(item);
        parsed.add(
          BrokerAuditLogModel(
            timestamp: (map['timestamp'] ?? '').toString(),
            brokerName:
                (map['brokerName'] ?? map['broker'] ?? map['symbol'] ?? 'Paytm')
                    .toString(),
            action: (map['action'] ?? map['event'] ?? 'EVENT').toString(),
            details: (map['details'] ?? map['message'] ?? map['reason'] ?? '')
                .toString(),
            status: (map['status'] ?? 'UNKNOWN').toString(),
          ),
        );
      }

      _auditLogs = parsed;
      _auditLogsState = parsed.isEmpty
          ? BrokerDataFetchState.empty
          : BrokerDataFetchState.loaded;
    } on TimeoutException {
      _auditLogs = const [];
      _auditLogsState = BrokerDataFetchState.error;
      _auditLogsError = 'Timed out fetching audit logs.';
    } catch (_) {
      _auditLogs = const [];
      _auditLogsState = BrokerDataFetchState.error;
      _auditLogsError = 'Unable to reach audit log endpoint.';
    } finally {
      notifyListeners();
    }
  }

  static BrokerType _mapBrokerType(String rawName) {
    final lower = rawName.trim().toLowerCase();
    if (lower.contains('zerodha') || lower.contains('kite')) {
      return BrokerType.zerodhaKite;
    }
    if (lower.contains('angel')) {
      return BrokerType.angelOne;
    }
    if (lower.contains('dhan')) {
      return BrokerType.dhan;
    }
    if (lower.contains('upstox')) {
      return BrokerType.upstox;
    }
    return BrokerType.paytmMoney;
  }

  static String _formatEpoch(double epochSeconds) {
    final dt = DateTime.fromMillisecondsSinceEpoch(
      (epochSeconds * 1000).round(),
      isUtc: true,
    ).toLocal();
    final hh = dt.hour.toString().padLeft(2, '0');
    final mm = dt.minute.toString().padLeft(2, '0');
    final ss = dt.second.toString().padLeft(2, '0');
    return '$hh:$mm:$ss';
  }

  void logAction(
    String brokerName,
    String action,
    String details,
    String status,
  ) {
    _auditLogs = [
      BrokerAuditLogModel(
        timestamp: DateTime.now().toIso8601String(),
        brokerName: brokerName,
        action: action,
        details: details,
        status: status,
      ),
      ..._auditLogs,
    ];
    notifyListeners();
    debugPrint(
      '[BROKER-ORCHESTRATOR] [$action] $brokerName: $details ($status)',
    );
  }

  void switchActiveBroker(BrokerType newBroker) {
    _activeBroker = newBroker;
    logAction(
      newBroker.name,
      'SWITCH_BROKER',
      'Active broker switched to ${newBroker.name}',
      'SUCCESS',
    );
  }
}
