import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'package:flutter/foundation.dart';
import '../auth/trading_auth_manager.dart';
import '../config/qa_config.dart';
import 'api_config.dart';

enum WebSocketConnectionState {
  disconnected,
  connecting,
  connected,
  reconnecting,
}

class LiveEventModel {
  final String topic;
  final String eventType;
  final Map<String, dynamic> data;
  final DateTime timestamp;

  const LiveEventModel({
    required this.topic,
    required this.eventType,
    required this.data,
    required this.timestamp,
  });

  factory LiveEventModel.fromJson(Map<String, dynamic> json) {
    final rawData = json['data'];
    final Map<String, dynamic> parsedData;
    if (rawData is Map<String, dynamic>) {
      parsedData = rawData;
    } else if (rawData is Map) {
      parsedData = rawData.map((k, v) => MapEntry(k.toString(), v));
    } else {
      parsedData = {};
    }

    return LiveEventModel(
      topic: json['topic'] as String? ?? 'global',
      eventType: json['event_type'] as String? ?? 'tick',
      data: parsedData,
      timestamp: DateTime.tryParse(json['timestamp'] as String? ?? '') ?? DateTime.now(),
    );
  }

  Map<String, dynamic> toJson() {
    return {
      'topic': topic,
      'event_type': eventType,
      'data': data,
      'timestamp': timestamp.toIso8601String(),
    };
  }

  @override
  String toString() =>
      'LiveEventModel(topic: $topic, eventType: $eventType, timestamp: $timestamp)';
}

class WebSocketManager {
  static final WebSocketManager _instance = WebSocketManager._internal();
  factory WebSocketManager() => _instance;
  static WebSocketManager get instance => _instance;
  WebSocketManager._internal();

  /// Pluggable WebSocket connector for unit testing; defaults to real dart:io WebSocket.connect.
  @visibleForTesting
  static Future<WebSocket> Function(String url, {Map<String, dynamic>? headers})
      webSocketConnector = (String url, {Map<String, dynamic>? headers}) =>
          WebSocket.connect(url, headers: headers);

  WebSocketConnectionState _connectionState =
      WebSocketConnectionState.disconnected;
  StreamController<WebSocketConnectionState> _stateController =
      StreamController<WebSocketConnectionState>.broadcast();
  StreamController<LiveEventModel> _eventStreamController =
      StreamController<LiveEventModel>.broadcast();

  WebSocket? _webSocket;
  StreamSubscription<dynamic>? _socketSubscription;

  Timer? _heartbeatTimer;
  Timer? _reconnectTimer;
  int _reconnectAttempts = 0;
  final Set<String> _subscribedTopics = {};
  final Set<String> _normalizedSubscribedTopics = {};

  String? _lastExplicitUrl;
  bool _manualDisconnect = false;
  bool _isDisposed = false;
  int _connectionGeneration = 0;

  bool _isStaleAttempt(int attemptId) =>
      attemptId != _connectionGeneration || _manualDisconnect || _isDisposed;

  void _closeOrphanSocket(WebSocket ws) {
    try {
      ws.close();
    } catch (_) {}
  }

  int get reconnectAttempts => _reconnectAttempts;
  WebSocketConnectionState get connectionState => _connectionState;
  Stream<WebSocketConnectionState> get stateStream => _stateController.stream;
  Stream<LiveEventModel> get eventStream => _eventStreamController.stream;
  Set<String> get subscribedTopics => Set.unmodifiable(_subscribedTopics);

  /// Initiates a real WebSocket connection using the secure WSS/WS URL from [ApiConfig.wsUrl].
  ///
  /// - Automatically injects the provisioned Trading API Key into the `X-Api-Key` handshake header.
  /// - Strictly rejects unencrypted remote connections in production mode via [ApiConfig.wsUrl].
  /// - Never transmits credentials via query parameters.
  /// - Never uses Administrator tokens.
  void connect({String? url}) {
    if (QaConfig.isQaMode) {
      debugPrint('[WebSocketManager] Disabled in RR_QA_MODE.');
      _cleanupSocket();
      _setConnectionState(WebSocketConnectionState.disconnected);
      return;
    }
    if (_connectionState == WebSocketConnectionState.connected ||
        _connectionState == WebSocketConnectionState.connecting) {
      debugPrint('[WebSocketManager] Already $_connectionState. Ignoring connect().');
      return;
    }

    _manualDisconnect = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;

    // Ensure controllers are open even if previously disposed
    _ensureControllersOpen();

    final resolvedUrl = (url == null || url.trim().isEmpty || url.contains('80.225.242.87'))
        ? ApiConfig.wsUrl
        : url.trim();

    if (resolvedUrl.isEmpty) {
      debugPrint('[WebSocketManager] Cannot connect: Invalid or rejected WebSocket URL.');
      _cleanupSocket();
      _setConnectionState(WebSocketConnectionState.disconnected);
      return;
    }

    _lastExplicitUrl = url;
    final attemptId = ++_connectionGeneration;
    _setConnectionState(WebSocketConnectionState.connecting);
    debugPrint('[WebSocketManager] Connecting to $resolvedUrl');

    _establishConnection(resolvedUrl, attemptId);
  }

  void _ensureControllersOpen() {
    if (_stateController.isClosed) {
      _stateController = StreamController<WebSocketConnectionState>.broadcast();
    }
    if (_eventStreamController.isClosed) {
      _eventStreamController = StreamController<LiveEventModel>.broadcast();
    }
    _isDisposed = false;
  }

  Future<void> _establishConnection(String targetUrl, int attemptId) async {
    Map<String, dynamic>? headers;
    try {
      final tradingKey = await TradingAuthManager.instance.getTradingKey();
      if (tradingKey != null && tradingKey.isNotEmpty) {
        headers = {'X-Api-Key': tradingKey};
      }
    } catch (e) {
      debugPrint('[WebSocketManager] Error retrieving trading key from secure storage: $e');
    }

    if (_isStaleAttempt(attemptId)) {
      debugPrint('[WebSocketManager] Connection aborted: client was disconnected, disposed, or superseded.');
      return;
    }

    try {
      _cleanupSocket();

      bool timedOut = false;
      bool closedOrphan = false;
      void closeOrphanOnce(WebSocket socket) {
        if (closedOrphan) return;
        closedOrphan = true;
        _closeOrphanSocket(socket);
      }

      // Future.timeout() stops awaiting after 10s but does NOT cancel the underlying
      // TCP/TLS/WebSocket handshake. Attach a completion listener directly to the
      // raw Future so any late-resolving socket is closed immediately and any late
      // error is safely ignored without affecting a newer attempt.
      final Future<WebSocket> rawConnectFuture = webSocketConnector(
        targetUrl,
        headers: headers,
      );

      unawaited(
        rawConnectFuture.then(
          (WebSocket lateWs) {
            if (timedOut || _isStaleAttempt(attemptId)) {
              debugPrint(
                '[WebSocketManager] Closing late/orphaned WebSocket from stale attempt #$attemptId.',
              );
              closeOrphanOnce(lateWs);
            }
          },
          onError: (Object _) {
            // Active-attempt errors are handled by the awaiting try/catch below;
            // late errors after timeout or supersession are safely ignored.
          },
        ),
      );

      final ws = await rawConnectFuture.timeout(
        const Duration(seconds: 10),
        onTimeout: () {
          timedOut = true;
          throw TimeoutException(
            'WebSocket handshake timed out after 10s',
            const Duration(seconds: 10),
          );
        },
      );

      if (_isStaleAttempt(attemptId)) {
        debugPrint('[WebSocketManager] Connection aborted after handshake.');
        closeOrphanOnce(ws);
        return;
      }

      _webSocket = ws;
      _reconnectAttempts = 0;
      _setConnectionState(WebSocketConnectionState.connected);
      debugPrint('[WebSocketManager] Connected cleanly to WebSocket stream.');

      // Restore active topic subscriptions
      _restoreSubscriptions();

      // Start application-level heartbeat
      _startHeartbeat();

      // Listen to incoming messages
      _socketSubscription = ws.listen(
        (dynamic rawData) {
          if (_isStaleAttempt(attemptId)) {
            return;
          }
          _handleIncomingData(rawData);
        },
        onError: (dynamic error) {
          if (_isStaleAttempt(attemptId)) {
            return;
          }
          debugPrint('[WebSocketManager] WebSocket stream error: $error');
          _handleConnectionFailure(targetUrl, attemptId: attemptId);
        },
        onDone: () {
          if (_isStaleAttempt(attemptId)) {
            return;
          }
          debugPrint('[WebSocketManager] WebSocket stream closed by remote or local host.');
          _handleConnectionFailure(targetUrl, attemptId: attemptId);
        },
        cancelOnError: true,
      );
    } catch (e) {
      if (_isStaleAttempt(attemptId)) {
        debugPrint('[WebSocketManager] Ignoring failure from stale attempt #$attemptId: $e');
        return;
      }
      debugPrint('[WebSocketManager] Connection failed: $e');
      _handleConnectionFailure(targetUrl, attemptId: attemptId);
    }
  }

  void _handleIncomingData(dynamic rawData) {
    try {
      final String text;
      if (rawData is String) {
        text = rawData;
      } else if (rawData is List<int>) {
        text = utf8.decode(rawData);
      } else {
        text = rawData.toString();
      }

      final dynamic decoded = jsonDecode(text);
      if (decoded is! Map) {
        return;
      }
      final Map<String, dynamic> data =
          decoded.map((k, v) => MapEntry(k.toString(), v));
      final eventType = data['event_type']?.toString().toLowerCase() ?? '';

      if (eventType == 'pong') {
        debugPrint('[WebSocketManager] Heartbeat Ping -> Pong OK');
        return;
      }

      if (eventType == 'connected') {
        debugPrint('[WebSocketManager] Server connected: ${data['message'] ?? ''}');
        return;
      }

      if (eventType == 'subscribed') {
        debugPrint('[WebSocketManager] Server confirmed subscription: ${data['topics']}');
        return;
      }

      if (eventType == 'unsubscribed') {
        debugPrint('[WebSocketManager] Server confirmed unsubscription: ${data['topics']}');
        return;
      }

      if (eventType == 'error') {
        debugPrint('[WebSocketManager] Server error message: ${data['message']}');
        return;
      }

      final event = LiveEventModel.fromJson(data);
      pushEvent(event);
    } catch (e) {
      debugPrint('[WebSocketManager] Error processing incoming WebSocket frame: $e');
    }
  }

  void _handleConnectionFailure(String targetUrl, {int? attemptId}) {
    if (attemptId != null && attemptId != _connectionGeneration) {
      return;
    }
    _connectionGeneration++;
    _cleanupSocket();
    if (_manualDisconnect || _isDisposed) {
      _setConnectionState(WebSocketConnectionState.disconnected);
      return;
    }
    _scheduleReconnect();
  }

  void _scheduleReconnect() {
    _reconnectTimer?.cancel();
    _reconnectTimer = null;

    if (_manualDisconnect || _isDisposed) {
      return;
    }

    _reconnectAttempts++;
    final delaySeconds = _getReconnectDelaySeconds(_reconnectAttempts);
    final scheduledGeneration = _connectionGeneration;

    _setConnectionState(WebSocketConnectionState.reconnecting);
    debugPrint('[WebSocketManager] Reconnecting in ${delaySeconds}s (attempt $_reconnectAttempts)...');

    _reconnectTimer = Timer(Duration(seconds: delaySeconds), () {
      if (!_manualDisconnect &&
          !_isDisposed &&
          scheduledGeneration == _connectionGeneration) {
        final targetUrl = (_lastExplicitUrl == null ||
                _lastExplicitUrl!.trim().isEmpty ||
                _lastExplicitUrl!.contains('80.225.242.87'))
            ? ApiConfig.wsUrl
            : _lastExplicitUrl!.trim();

        if (targetUrl.isEmpty) {
          debugPrint('[WebSocketManager] Aborting reconnect: WebSocket URL is empty or rejected.');
          _setConnectionState(WebSocketConnectionState.disconnected);
          return;
        }

        final attemptId = ++_connectionGeneration;
        _setConnectionState(WebSocketConnectionState.connecting);
        _establishConnection(targetUrl, attemptId);
      }
    });
  }

  /// Calculates exponential backoff delay in seconds: 1, 2, 4, 8, 16, capped at 30.
  static int _getReconnectDelaySeconds(int attempt) {
    if (attempt <= 1) return 1;
    final exponent = (attempt - 1).clamp(0, 5);
    final delay = 1 << exponent;
    return math.min(delay, 30);
  }

  @visibleForTesting
  static int calculateBackoffDelay(int attempt) =>
      _getReconnectDelaySeconds(attempt);

  void _setConnectionState(WebSocketConnectionState newState) {
    if (_connectionState != newState) {
      _connectionState = newState;
      if (!_stateController.isClosed) {
        _stateController.add(_connectionState);
      }
    }
  }

  /// Canonical topic-normalization helper consistent with backend MarketBroadcaster:
  /// - Trims whitespace and normalizes symbol case to uppercase
  /// - Preserves special topics (*, GLOBAL, MARKET, SYSTEM)
  /// - Strips leading 'ticker:' prefix (case-insensitive)
  /// - Strips trailing '.NS' and '.BO' suffixes (case-insensitive)
  /// - Preserves numeric security IDs
  static String normalizeTopic(String topic) {
    var clean = topic.trim().toUpperCase();
    if (clean.isEmpty) {
      return '';
    }
    if (clean == '*' ||
        clean == 'GLOBAL' ||
        clean == 'MARKET' ||
        clean == 'SYSTEM') {
      return clean;
    }
    if (clean.startsWith('TICKER:')) {
      clean = clean.substring(7).trim();
    }
    if (clean.endsWith('.NS') || clean.endsWith('.BO')) {
      clean = clean.substring(0, clean.length - 3).trim();
    }
    if (clean.isEmpty) {
      return '';
    }
    return clean;
  }

  void _syncNormalizedTopics() {
    _normalizedSubscribedTopics
      ..clear()
      ..addAll(
        _subscribedTopics.map(normalizeTopic).where((t) => t.isNotEmpty),
      );
  }

  void subscribe(String topic) {
    final trimmed = topic.trim();
    if (trimmed.isEmpty) return;

    final upperTarget = trimmed.toUpperCase();
    final alreadySubscribed =
        _subscribedTopics.any((t) => t.toUpperCase() == upperTarget);
    if (alreadySubscribed) {
      debugPrint('[WebSocketManager] Already subscribed to topic (suppressed duplicate): $trimmed');
      return;
    }

    _subscribedTopics.add(trimmed);
    _syncNormalizedTopics();
    debugPrint('[WebSocketManager] Subscribed to topic: $trimmed');

    if (_connectionState == WebSocketConnectionState.connected && _webSocket != null) {
      try {
        final payload = jsonEncode({
          'action': 'subscribe',
          'topics': [trimmed],
        });
        _webSocket?.add(payload);
      } catch (e) {
        debugPrint('[WebSocketManager] Failed to send subscribe frame: $e');
      }
    }
  }

  void subscribeAll(Iterable<String> topics) {
    final existingUpper =
        _subscribedTopics.map((t) => t.toUpperCase()).toSet();
    final newlyAdded = <String>[];

    for (final raw in topics) {
      final trimmed = raw.trim();
      if (trimmed.isEmpty) continue;
      if (existingUpper.add(trimmed.toUpperCase())) {
        _subscribedTopics.add(trimmed);
        newlyAdded.add(trimmed);
      }
    }

    if (newlyAdded.isEmpty) {
      debugPrint('[WebSocketManager] All batch topics already subscribed or empty (suppressed duplicate).');
      return;
    }

    _syncNormalizedTopics();
    for (final t in newlyAdded) {
      debugPrint('[WebSocketManager] Subscribed to topic: $t');
    }

    if (_connectionState == WebSocketConnectionState.connected && _webSocket != null) {
      try {
        final payload = jsonEncode({
          'action': 'subscribe',
          'topics': newlyAdded,
        });
        _webSocket?.add(payload);
      } catch (e) {
        debugPrint('[WebSocketManager] Failed to send subscribe frame: $e');
      }
    }
  }

  void unsubscribe(String topic) {
    final trimmed = topic.trim();
    if (trimmed.isEmpty) return;

    final upperTarget = trimmed.toUpperCase();
    final removedTopics =
        _subscribedTopics.where((t) => t.toUpperCase() == upperTarget).toList();
    if (removedTopics.isEmpty) {
      debugPrint('[WebSocketManager] Topic not subscribed; ignoring unsubscribe: $trimmed');
      return;
    }

    _subscribedTopics.removeAll(removedTopics);
    _syncNormalizedTopics();
    debugPrint('[WebSocketManager] Unsubscribed from topic: $trimmed');

    if (_connectionState == WebSocketConnectionState.connected && _webSocket != null) {
      try {
        final payload = jsonEncode({
          'action': 'unsubscribe',
          'topics': [trimmed],
        });
        _webSocket?.add(payload);
      } catch (e) {
        debugPrint('[WebSocketManager] Failed to send unsubscribe frame: $e');
      }
    }
  }

  void _restoreSubscriptions() {
    if (_subscribedTopics.isEmpty || _webSocket == null) {
      return;
    }
    try {
      final seenUpper = <String>{};
      final uniqueTopics = <String>[];
      for (final topic in _subscribedTopics) {
        final trimmed = topic.trim();
        if (trimmed.isEmpty) continue;
        if (seenUpper.add(trimmed.toUpperCase())) {
          uniqueTopics.add(trimmed);
        }
      }
      if (uniqueTopics.isEmpty) {
        return;
      }
      final payload = jsonEncode({
        'action': 'subscribe',
        'topics': uniqueTopics,
      });
      _webSocket?.add(payload);
      debugPrint('[WebSocketManager] Restored subscriptions for topics: ${uniqueTopics.join(', ')}');
    } catch (e) {
      debugPrint('[WebSocketManager] Failed to restore subscriptions: $e');
    }
  }

  void _startHeartbeat() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = Timer.periodic(const Duration(seconds: 15), (_) {
      if (_connectionState == WebSocketConnectionState.connected && _webSocket != null) {
        try {
          _webSocket?.add(jsonEncode({'action': 'ping'}));
        } catch (e) {
          debugPrint('[WebSocketManager] Heartbeat ping failed: $e');
        }
      }
    });
  }

  bool _shouldDeliverEvent(LiveEventModel event) {
    final normalizedEventType = event.eventType.trim().toLowerCase();
    final normalizedEventTopic = normalizeTopic(event.topic);

    // Preserve existing global broadcast behavior (non-broker_status 'global' events)
    if (normalizedEventType != 'broker_status' &&
        normalizedEventTopic == 'GLOBAL') {
      return true;
    }

    // Wildcard '*' subscription receives all non-control events
    if (_normalizedSubscribedTopics.contains('*')) {
      return true;
    }

    // Broker-status / system events require explicit SYSTEM, GLOBAL, or '*' subscription
    if (normalizedEventType == 'broker_status' ||
        normalizedEventTopic == 'SYSTEM') {
      return _normalizedSubscribedTopics.contains('SYSTEM') ||
          _normalizedSubscribedTopics.contains('GLOBAL');
    }

    // GLOBAL receives general stream events; MARKET receives market tick events
    if (_normalizedSubscribedTopics.contains('GLOBAL')) {
      return true;
    }
    if (normalizedEventType == 'tick' &&
        _normalizedSubscribedTopics.contains('MARKET')) {
      return true;
    }

    // Match against normalized event.topic
    if (normalizedEventTopic.isNotEmpty &&
        _normalizedSubscribedTopics.contains(normalizedEventTopic)) {
      return true;
    }

    // For tick events, also compare data.symbol and data.security_id
    if (normalizedEventType == 'tick') {
      final rawSymbol = event.data['symbol'];
      if (rawSymbol != null) {
        final normalizedSymbol = normalizeTopic(rawSymbol.toString());
        if (normalizedSymbol.isNotEmpty &&
            _normalizedSubscribedTopics.contains(normalizedSymbol)) {
          return true;
        }
      }

      final rawSecurityId = event.data['security_id'];
      if (rawSecurityId != null) {
        final normalizedSecId = normalizeTopic(rawSecurityId.toString());
        if (normalizedSecId.isNotEmpty &&
            _normalizedSubscribedTopics.contains(normalizedSecId)) {
          return true;
        }
      }
    }

    return false;
  }

  void pushEvent(LiveEventModel event) {
    if (!_eventStreamController.isClosed &&
        _connectionState == WebSocketConnectionState.connected &&
        _shouldDeliverEvent(event)) {
      _eventStreamController.add(event);
    }
  }

  void _cleanupSocket() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    _socketSubscription?.cancel();
    _socketSubscription = null;
    try {
      _webSocket?.close();
    } catch (_) {}
    _webSocket = null;
  }

  void disconnect() {
    _manualDisconnect = true;
    _connectionGeneration++;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _cleanupSocket();
    _setConnectionState(WebSocketConnectionState.disconnected);
    debugPrint('[WebSocketManager] Disconnected from WebSocket stream.');
  }

  void dispose() {
    _isDisposed = true;
    disconnect();
    _stateController.close();
    _eventStreamController.close();
  }

  @visibleForTesting
  void resetForTesting() {
    disconnect();
    _reconnectAttempts = 0;
    _subscribedTopics.clear();
    _normalizedSubscribedTopics.clear();
    _lastExplicitUrl = null;
    _ensureControllersOpen();
    webSocketConnector = (String url, {Map<String, dynamic>? headers}) =>
        WebSocket.connect(url, headers: headers);
  }
}
