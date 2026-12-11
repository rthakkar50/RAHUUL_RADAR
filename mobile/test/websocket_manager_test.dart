import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/network/api_config.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/websocket_manager.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Deterministic in-memory FakeWebSocket implementing dart:io [WebSocket].
class FakeWebSocket extends Stream<dynamic> implements WebSocket {
  final StreamController<dynamic> _incomingController =
      StreamController<dynamic>();
  final Completer<void> _doneCompleter = Completer<void>();

  final List<dynamic> sentFrames = [];
  bool isClosed = false;
  int closeCallCount = 0;
  int _readyState = WebSocket.open;
  int? _closeCode;
  String? _closeReason;

  @override
  Duration? pingInterval;

  bool get hasListener => _incomingController.hasListener;

  @override
  int get readyState => _readyState;

  @override
  String get extensions => '';

  @override
  String? get protocol => null;

  @override
  int? get closeCode => _closeCode;

  @override
  String? get closeReason => _closeReason;

  @override
  Future<void> get done => _doneCompleter.future;

  @override
  StreamSubscription<dynamic> listen(
    void Function(dynamic event)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) {
    return _incomingController.stream.listen(
      onData,
      onError: onError,
      onDone: onDone,
      cancelOnError: cancelOnError,
    );
  }

  @override
  void add(dynamic data) {
    if (isClosed) {
      throw StateError('Cannot send frame on closed FakeWebSocket');
    }
    sentFrames.add(data);
  }

  @override
  void addUtf8Text(List<int> bytes) {
    add(utf8.decode(bytes));
  }

  @override
  void addError(Object error, [StackTrace? stackTrace]) {
    if (!_doneCompleter.isCompleted) {
      _doneCompleter.completeError(error, stackTrace);
    }
  }

  @override
  Future<void> addStream(Stream<dynamic> stream) async {
    await for (final item in stream) {
      add(item);
    }
  }

  @override
  Future<void> close([int? code, String? reason]) async {
    closeCallCount++;
    if (isClosed) return;
    isClosed = true;
    _readyState = WebSocket.closed;
    _closeCode = code;
    _closeReason = reason;
    if (!_incomingController.isClosed) {
      await _incomingController.close();
    }
    if (!_doneCompleter.isCompleted) {
      _doneCompleter.complete();
    }
  }

  void simulateServerJson(Map<String, dynamic> payload) {
    if (!_incomingController.isClosed) {
      _incomingController.add(jsonEncode(payload));
    }
  }

  void simulateServerRaw(dynamic data) {
    if (!_incomingController.isClosed) {
      _incomingController.add(data);
    }
  }

  void simulateServerError(Object error) {
    if (!_incomingController.isClosed) {
      _incomingController.addError(error);
    }
  }

  Future<void> simulateServerClose([int? code = 1000, String? reason]) async {
    await close(code, reason);
  }

  List<Map<String, dynamic>> get decodedSentJsonFrames {
    return sentFrames
        .whereType<String>()
        .map((s) => jsonDecode(s) as Map<String, dynamic>)
        .toList();
  }
}

class _RecordedConnectCall {
  final String url;
  final Map<String, dynamic>? headers;
  final FakeWebSocket? socket;

  _RecordedConnectCall({
    required this.url,
    required this.headers,
    this.socket,
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late WebSocketManager wsManager;
  late NetworkManager networkManager;
  late List<_RecordedConnectCall> connectCalls;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});

    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    networkManager.setEnvForTesting('Production');
    networkManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);

    wsManager = WebSocketManager();
    wsManager.resetForTesting();

    connectCalls = [];
  });

  tearDown(() {
    wsManager.resetForTesting();
    networkManager.clearCachedTradingKey();
    networkManager.setEnvForTesting('Production');
    networkManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
    FlutterSecureStorage.setMockInitialValues({});
  });

  group('1. Connection lifecycle', () {
    testWidgets('1.1 Initial state is disconnected with zero attempts and empty topics',
        (tester) async {
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);
      expect(wsManager.reconnectAttempts, 0);
      expect(wsManager.subscribedTopics, isEmpty);
      expect(identical(WebSocketManager(), WebSocketManager.instance), isTrue);
    });

    testWidgets('1.2 Successful connection emits states and delivers subscribed LiveEventModel',
        (tester) async {
      FlutterSecureStorage.setMockInitialValues({
        'radar_trading_api_key': 'trading_key_lifecycle_123',
      });

      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(
          url: url,
          headers: headers,
          socket: fakeSocket,
        ));
        return fakeSocket;
      };

      final states = <WebSocketConnectionState>[];
      final events = <LiveEventModel>[];
      final stateSub = wsManager.stateStream.listen(states.add);
      final eventSub = wsManager.eventStream.listen(events.add);

      wsManager.subscribe('NSE_INDEX|Nifty 50');
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      wsManager.connect();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      await tester.pump();
      await tester.pump();

      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(wsManager.reconnectAttempts, 0);
      expect(states, [
        WebSocketConnectionState.connecting,
        WebSocketConnectionState.connected,
      ]);
      expect(connectCalls.length, 1);
      expect(connectCalls.first.url, 'wss://rahuulradar.duckdns.org/api/v1/ws');
      expect(fakeSocket.hasListener, isTrue);

      // Push live tick for subscribed topic + unrelated topic
      fakeSocket.simulateServerJson({
        'topic': 'NSE_INDEX|Nifty 50',
        'event_type': 'tick',
        'data': {'ltp': 24650.75},
        'timestamp': '2026-11-12T10:15:00Z',
      });
      fakeSocket.simulateServerJson({
        'topic': 'NSE_EQ|UNSUBSCRIBED',
        'event_type': 'tick',
        'data': {'ltp': 100.0},
        'timestamp': '2026-11-12T10:15:01Z',
      });
      await tester.pump();

      expect(events.length, 1);
      expect(events.first.topic, 'NSE_INDEX|Nifty 50');
      expect(events.first.eventType, 'tick');
      expect(events.first.data['ltp'], 24650.75);

      wsManager.disconnect();
      unawaited(stateSub.cancel());
      unawaited(eventSub.cancel());
    });

    testWidgets('1.3 Duplicate connect() calls while connecting or connected are prevented',
        (tester) async {
      final handshakeCompleter = Completer<WebSocket>();
      final fakeSocket = FakeWebSocket();

      WebSocketManager.webSocketConnector = (url, {headers}) {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return handshakeCompleter.future;
      };

      // First call enters connecting
      wsManager.connect();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);
      await tester.pump();
      expect(connectCalls.length, 1);

      // Second call while still connecting must be ignored
      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);

      // Finish handshake -> connected
      handshakeCompleter.complete(fakeSocket);
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      // Third call while connected must also be ignored
      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);

      wsManager.disconnect();
    });

    testWidgets('1.4 Manual disconnect closes socket and aborts in-flight handshake cleanly',
        (tester) async {
      // Part A: Disconnect before getTradingKey() completes aborts before connector call
      final earlyCompleter = Completer<WebSocket>();
      WebSocketManager.webSocketConnector = (url, {headers}) {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return earlyCompleter.future;
      };

      wsManager.connect();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);
      wsManager.disconnect();
      await tester.pump();
      expect(connectCalls, isEmpty);
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Part B: Disconnect while WebSocket.connect() handshake is in-flight
      final handshakeCompleter = Completer<WebSocket>();
      final fakeSocket = FakeWebSocket();

      WebSocketManager.webSocketConnector = (url, {headers}) {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return handshakeCompleter.future;
      };

      wsManager.connect();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      // Pump microtasks so getTradingKey() resolves and webSocketConnector() is entered
      await tester.pump();
      expect(connectCalls.length, 1);

      // Disconnect before handshake resolves
      wsManager.disconnect();
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Late handshake resolution must close the socket immediately and stay disconnected
      handshakeCompleter.complete(fakeSocket);
      await tester.pump();

      expect(fakeSocket.isClosed, isTrue);
      expect(fakeSocket.hasListener, isFalse);
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Advancing time must not trigger reconnect
      await tester.pump(const Duration(seconds: 60));
      expect(connectCalls.length, 1);
    });

    testWidgets('1.5 dispose() cleans up active connection and re-connecting recovers safely',
        (tester) async {
      final sockets = <FakeWebSocket>[];
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        final ws = FakeWebSocket();
        sockets.add(ws);
        return ws;
      };

      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(sockets.length, 1);
      expect(sockets.first.hasListener, isTrue);

      wsManager.dispose();
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);
      expect(sockets.first.isClosed, isTrue);
      expect(sockets.first.hasListener, isFalse);

      // Re-connecting singleton after dispose must recreate controllers cleanly
      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(sockets.length, 2);

      wsManager.disconnect();
    });

    testWidgets('1.6 Connection failure and handshake timeout (10s) trigger safe failure handling',
        (tester) async {
      // Part A: Immediate SocketException
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        throw const SocketException('Simulated connection refused');
      };

      wsManager.connect();
      await tester.pump();

      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);
      expect(wsManager.reconnectAttempts, 1);

      wsManager.disconnect();

      // Part B: Hanging handshake hits 10-second timeout
      final hangingCompleter = Completer<WebSocket>();
      WebSocketManager.webSocketConnector = (url, {headers}) => hangingCompleter.future;

      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      await tester.pump(const Duration(seconds: 9));
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      await tester.pump(const Duration(seconds: 2));
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      wsManager.disconnect();
    });

    testWidgets('1.7 Rejected or invalid ApiConfig.wsUrl aborts connect safely',
        (tester) async {
      networkManager.setEnvForTesting('Development');
      networkManager.setActiveUrlForTesting('');

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      expect(ApiConfig.wsUrl, isEmpty);

      wsManager.connect();
      await tester.pump();

      expect(connectCalls, isEmpty);
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);
      expect(wsManager.reconnectAttempts, 0);
    });

    testWidgets('1.8 Obsolete hardcoded IP URL is ignored in favor of ApiConfig.wsUrl',
        (tester) async {
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect(url: 'ws://80.225.242.87:8000/ws/v1');
      await tester.pump();

      expect(connectCalls.length, 1);
      expect(connectCalls.first.url, 'wss://rahuulradar.duckdns.org/api/v1/ws');

      wsManager.disconnect();
    });
  });

  group('2. Authentication', () {
    testWidgets('2.1 Trading API key is transmitted strictly in X-Api-Key handshake header',
        (tester) async {
      const tradingSecret = 'radar_live_trading_secret_987654';
      FlutterSecureStorage.setMockInitialValues({
        'radar_trading_api_key': tradingSecret,
      });

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();

      expect(connectCalls.length, 1);
      final headers = connectCalls.first.headers;
      expect(headers, isNotNull);
      expect(headers!.keys, ['X-Api-Key']);
      expect(headers['X-Api-Key'], tradingSecret);

      wsManager.disconnect();
    });

    testWidgets('2.2 Admin token is NEVER sent in WebSocket headers',
        (tester) async {
      const tradingSecret = 'trading_key_isolated_111';
      const adminSecret = 'super_secret_admin_token_999';
      FlutterSecureStorage.setMockInitialValues({
        'radar_trading_api_key': tradingSecret,
        'radar_admin_api_token': adminSecret,
      });

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();

      expect(connectCalls.length, 1);
      final headers = connectCalls.first.headers!;
      expect(headers['X-Api-Key'], tradingSecret);
      expect(headers.containsKey('X-Admin-Token'), isFalse);
      expect(headers.containsKey('x-admin-token'), isFalse);
      expect(headers.containsKey('Authorization'), isFalse);
      expect(headers.values.any((v) => v.toString().contains(adminSecret)), isFalse);

      wsManager.disconnect();
    });

    testWidgets('2.3 Credentials never appear in URL or query parameters',
        (tester) async {
      const tradingSecret = 'secret_trading_key_no_query_leak';
      const adminSecret = 'secret_admin_key_no_query_leak';
      FlutterSecureStorage.setMockInitialValues({
        'radar_trading_api_key': tradingSecret,
        'radar_admin_api_token': adminSecret,
      });

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();

      final uri = Uri.parse(connectCalls.first.url);
      expect(uri.hasQuery, isFalse);
      expect(uri.queryParameters, isEmpty);
      expect(connectCalls.first.url.contains(tradingSecret), isFalse);
      expect(connectCalls.first.url.contains(adminSecret), isFalse);

      wsManager.disconnect();
    });

    testWidgets('2.4 Missing Trading key connects safely with null headers',
        (tester) async {
      FlutterSecureStorage.setMockInitialValues({});

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();

      expect(connectCalls.length, 1);
      expect(connectCalls.first.headers, isNull);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      wsManager.disconnect();
    });

    testWidgets('2.5 Secure storage read exception degrades safely without crashing',
        (tester) async {
      const storageChannel =
          MethodChannel('plugins.it_nomads.com/flutter_secure_storage');
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(storageChannel, (call) async {
        throw PlatformException(code: 'KEYSTORE_ERROR', message: 'Locked');
      });

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();

      expect(connectCalls.length, 1);
      expect(connectCalls.first.headers, isNull);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      wsManager.disconnect();
    });
  });

  group('3. Reconnection', () {
    testWidgets('3.1 Exponential backoff calculation sequence is 1, 2, 4, 8, 16, 30, 30',
        (tester) async {
      expect(WebSocketManager.calculateBackoffDelay(1), 1);
      expect(WebSocketManager.calculateBackoffDelay(2), 2);
      expect(WebSocketManager.calculateBackoffDelay(3), 4);
      expect(WebSocketManager.calculateBackoffDelay(4), 8);
      expect(WebSocketManager.calculateBackoffDelay(5), 16);
      expect(WebSocketManager.calculateBackoffDelay(6), 30);
      expect(WebSocketManager.calculateBackoffDelay(7), 30);
      expect(WebSocketManager.calculateBackoffDelay(20), 30);
    });

    testWidgets('3.2 Live backoff timers follow 1, 2, 4, 8, 16, 30s and cap at 30s',
        (tester) async {
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        throw const SocketException('Server down');
      };

      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);
      expect(wsManager.reconnectAttempts, 1);
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      const expectedDelays = [1, 2, 4, 8, 16, 30, 30];
      for (var i = 0; i < expectedDelays.length; i++) {
        final delaySec = expectedDelays[i];
        final expectedCallsAfter = i + 2;

        // Just before scheduled delay expires: no attempt yet
        await tester.pump(Duration(milliseconds: delaySec * 1000 - 10));
        expect(connectCalls.length, expectedCallsAfter - 1);

        // Cross exact boundary (0ms cumulative drift): reconnect attempt fires and fails
        await tester.pump(const Duration(milliseconds: 10));
        expect(connectCalls.length, expectedCallsAfter);
        expect(wsManager.reconnectAttempts, i + 2);
      }

      wsManager.disconnect();
    });

    testWidgets('3.3 Successful reconnect resets reconnectAttempts to 0',
        (tester) async {
      var attempt = 0;
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        attempt++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (attempt < 3) {
          throw const SocketException('Temporary failure');
        }
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump(); // attempt 1 fails -> backoff 1s
      expect(wsManager.reconnectAttempts, 1);

      await tester.pump(const Duration(seconds: 1)); // attempt 2 fails -> backoff 2s
      expect(wsManager.reconnectAttempts, 2);

      await tester.pump(const Duration(seconds: 2)); // attempt 3 succeeds
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(wsManager.reconnectAttempts, 0);

      wsManager.disconnect();
    });

    testWidgets('3.4 Manual disconnect prevents scheduled reconnect',
        (tester) async {
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        throw const SocketException('Offline');
      };

      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      wsManager.disconnect();
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      await tester.pump(const Duration(seconds: 60));
      expect(connectCalls.length, 1);
    });

    testWidgets('3.5 Reconnect timer duplication is prevented on rapid failure or connect() override',
        (tester) async {
      final firstSocket = FakeWebSocket();
      var callCount = 0;

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        callCount++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (callCount == 1) return firstSocket;
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();
      expect(callCount, 1);

      // Fire error AND server close on first socket
      firstSocket.simulateServerError(const SocketException('Drop'));
      await firstSocket.simulateServerClose();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      // Explicitly calling connect() while reconnecting cancels timer and connects once immediately
      wsManager.connect();
      await tester.pump();
      expect(callCount, 2);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      // Wait past original 1s timer to confirm no duplicate third connection
      await tester.pump(const Duration(seconds: 5));
      expect(callCount, 2);

      wsManager.disconnect();
    });

    testWidgets('3.6 Reconnect dynamically re-resolves URL from ApiConfig.wsUrl',
        (tester) async {
      final firstSocket = FakeWebSocket();
      var callCount = 0;

      WebSocketManager.webSocketConnector = (url, {headers}) async {
        callCount++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (callCount == 1) return firstSocket;
        return FakeWebSocket();
      };

      wsManager.connect();
      await tester.pump();
      expect(connectCalls.first.url, 'wss://rahuulradar.duckdns.org/api/v1/ws');

      // Drop first socket
      await firstSocket.simulateServerClose();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      // Change environment / URL before backoff timer fires
      networkManager.setEnvForTesting('Development');
      networkManager.setActiveUrlForTesting('http://127.0.0.1:8000');

      await tester.pump(const Duration(seconds: 1));
      expect(connectCalls.length, 2);
      expect(connectCalls.last.url, 'ws://127.0.0.1:8000/api/v1/ws');

      wsManager.disconnect();
    });

    testWidgets('3.7 Reconnect aborts cleanly if ApiConfig.wsUrl becomes invalid/empty',
        (tester) async {
      final firstSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return firstSocket;
      };

      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);

      await firstSocket.simulateServerClose();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      // Switch to invalid base URL -> ApiConfig.wsUrl becomes ''
      networkManager.setEnvForTesting('Development');
      networkManager.setActiveUrlForTesting('');
      expect(ApiConfig.wsUrl, isEmpty);

      await tester.pump(const Duration(seconds: 1));
      expect(connectCalls.length, 1);
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);
    });
  });

  group('4. Subscription behavior', () {
    testWidgets('4.1 subscribe() and subscribeAll() send proper frames and ignore blanks',
        (tester) async {
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;

      wsManager.connect();
      await tester.pump();

      wsManager.subscribe('   ');
      wsManager.subscribe(' NSE_INDEX|Nifty 50 ');
      wsManager.subscribeAll(['NSE_EQ|RELIANCE', '', 'NSE_EQ|TCS']);

      expect(wsManager.subscribedTopics, {
        'NSE_INDEX|Nifty 50',
        'NSE_EQ|RELIANCE',
        'NSE_EQ|TCS',
      });

      final frames = fakeSocket.decodedSentJsonFrames;
      expect(frames.length, 2);
      expect(frames[0], {
        'action': 'subscribe',
        'topics': ['NSE_INDEX|Nifty 50'],
      });
      expect(frames[1], {
        'action': 'subscribe',
        'topics': ['NSE_EQ|RELIANCE', 'NSE_EQ|TCS'],
      });

      wsManager.disconnect();
    });

    testWidgets('4.2 unsubscribe() removes topic and sends unsubscribe frame while connected',
        (tester) async {
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;

      wsManager.subscribe('NSE_EQ|INFY');
      wsManager.connect();
      await tester.pump();

      // Clear initial restoration frame
      fakeSocket.sentFrames.clear();

      wsManager.unsubscribe('NSE_EQ|INFY');
      expect(wsManager.subscribedTopics, isEmpty);

      final frames = fakeSocket.decodedSentJsonFrames;
      expect(frames.length, 1);
      expect(frames.first, {
        'action': 'unsubscribe',
        'topics': ['NSE_EQ|INFY'],
      });

      wsManager.disconnect();
    });

    testWidgets('4.3 Active topics are restored automatically after reconnection',
        (tester) async {
      final sockets = <FakeWebSocket>[];
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        final ws = FakeWebSocket();
        sockets.add(ws);
        return ws;
      };

      wsManager.subscribe('NSE_INDEX|Nifty 50');
      wsManager.subscribe('NSE_EQ|HDFCBANK');
      wsManager.connect();
      await tester.pump();

      expect(sockets.length, 1);
      expect(sockets[0].decodedSentJsonFrames.first, {
        'action': 'subscribe',
        'topics': ['NSE_INDEX|Nifty 50', 'NSE_EQ|HDFCBANK'],
      });

      // Unsubscribe one topic before drop
      wsManager.unsubscribe('NSE_EQ|HDFCBANK');

      // Drop first socket
      await sockets[0].simulateServerClose();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      // Reconnect succeeds on second socket
      await tester.pump(const Duration(seconds: 1));
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(sockets.length, 2);

      // Only remaining active topic is restored
      expect(sockets[1].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['NSE_INDEX|Nifty 50'],
        }
      ]);

      wsManager.disconnect();
    });

    testWidgets('4.4 Duplicate subscriptions are deduplicated in state and on reconnect',
        (tester) async {
      final sockets = <FakeWebSocket>[];
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        final ws = FakeWebSocket();
        sockets.add(ws);
        return ws;
      };

      wsManager.subscribe('NSE_INDEX|Nifty 50');
      wsManager.subscribe('NSE_INDEX|Nifty 50');
      wsManager.subscribe('  NSE_INDEX|Nifty 50  ');
      expect(wsManager.subscribedTopics.length, 1);

      wsManager.connect();
      await tester.pump();

      expect(sockets[0].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['NSE_INDEX|Nifty 50'],
        }
      ]);

      // Drop and reconnect -> restored topic list has no duplicates
      await sockets[0].simulateServerClose();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));

      expect(sockets[1].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['NSE_INDEX|Nifty 50'],
        }
      ]);

      wsManager.disconnect();
    });

    testWidgets('4.5 pushEvent filters by subscribed, wildcard (*), global, and connected state',
        (tester) async {
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;

      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      // While disconnected, pushEvent is ignored
      wsManager.subscribe('NIFTY');
      wsManager.pushEvent(LiveEventModel(
        topic: 'NIFTY',
        eventType: 'tick',
        data: const {'ltp': 100},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events, isEmpty);

      // Connect -> subscribed and global events are delivered, unsubscribed dropped
      wsManager.connect();
      await tester.pump();

      wsManager.pushEvent(LiveEventModel(
        topic: 'NIFTY',
        eventType: 'tick',
        data: const {'ltp': 24000},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'global',
        eventType: 'notice',
        data: const {'msg': 'ok'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'OTHER',
        eventType: 'tick',
        data: const {'ltp': 50},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.map((e) => e.topic).toList(), ['NIFTY', 'global']);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });

  group('5. Heartbeat and cleanup', () {
    testWidgets('5.1 Ping frame is sent every 15 seconds while connected',
        (tester) async {
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;

      wsManager.connect();
      await tester.pump();

      expect(fakeSocket.decodedSentJsonFrames, isEmpty);

      // At 14s: no ping sent yet
      await tester.pump(const Duration(seconds: 14));
      expect(fakeSocket.decodedSentJsonFrames, isEmpty);

      // At 15s: first ping sent
      await tester.pump(const Duration(seconds: 1));
      expect(fakeSocket.decodedSentJsonFrames, [
        {'action': 'ping'}
      ]);

      // At 30s: second ping sent
      await tester.pump(const Duration(seconds: 15));
      expect(fakeSocket.decodedSentJsonFrames, [
        {'action': 'ping'},
        {'action': 'ping'},
      ]);

      wsManager.disconnect();
    });

    testWidgets('5.2 Pong and control frames are handled without leaking to eventStream',
        (tester) async {
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;

      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      wsManager.subscribe('*');
      wsManager.connect();
      await tester.pump();

      fakeSocket.simulateServerJson({
        'event_type': 'connected',
        'message': 'Connected to stream',
      });
      fakeSocket.simulateServerJson({
        'event_type': 'subscribed',
        'topics': ['*'],
      });
      fakeSocket.simulateServerJson({
        'event_type': 'pong',
        'timestamp': '2026-11-12T10:15:15Z',
      });
      fakeSocket.simulateServerJson({
        'event_type': 'unsubscribed',
        'topics': ['OLD'],
      });
      fakeSocket.simulateServerJson({
        'event_type': 'error',
        'message': 'Unknown action',
      });
      // Malformed JSON and non-map JSON must also not crash
      fakeSocket.simulateServerRaw('{not valid json');
      fakeSocket.simulateServerRaw('[1, 2, 3]');
      // Binary UTF-8 valid event must decode properly
      fakeSocket.simulateServerRaw(utf8.encode(jsonEncode({
        'topic': 'global',
        'event_type': 'status',
        'data': {'market': 'OPEN'},
      })));

      await tester.pump();

      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(events.length, 1);
      expect(events.first.topic, 'global');
      expect(events.first.eventType, 'status');
      expect(events.first.data['market'], 'OPEN');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('5.3 Socket error and close clean up subscription and stop heartbeat on old socket',
        (tester) async {
      final firstSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return firstSocket;
      };

      wsManager.connect();
      await tester.pump();
      expect(firstSocket.hasListener, isTrue);

      firstSocket.simulateServerError(const SocketException('Read error'));
      await tester.pump();

      expect(firstSocket.hasListener, isFalse);
      expect(firstSocket.isClosed, isTrue);
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);

      // No ping was written to closed socket
      expect(firstSocket.sentFrames, isEmpty);

      wsManager.disconnect();
    });

    testWidgets('5.4 dispose() leaves zero orphan heartbeat or reconnect timers',
        (tester) async {
      // Scenario A: Dispose while connected with active periodic heartbeat timer
      final fakeSocket = FakeWebSocket();
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        return fakeSocket;
      };

      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      wsManager.dispose();
      expect(fakeSocket.isClosed, isTrue);
      expect(fakeSocket.hasListener, isFalse);
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Advance clock across multiple heartbeat intervals -> zero pings or reconnects
      await tester.pump(const Duration(minutes: 2));
      expect(fakeSocket.sentFrames, isEmpty);
      expect(connectCalls.length, 1);

      // Scenario B: Dispose while in reconnecting backoff timer state
      wsManager.resetForTesting();
      connectCalls.clear();
      WebSocketManager.webSocketConnector = (url, {headers}) async {
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        throw const SocketException('Down');
      };

      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);
      expect(connectCalls.length, 1);

      wsManager.dispose();
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Advance clock well past max 30s backoff -> zero reconnect attempts
      await tester.pump(const Duration(minutes: 2));
      expect(connectCalls.length, 1);
      expect(tester.binding.hasScheduledFrame, isFalse);
    });
  });

  group('6. Late-handshake & orphaned-socket protection (STEP 249-C9M/C9N)', () {
    testWidgets(
        '6.1 Late successful handshake after 10s timeout closes orphan socket and preserves retry B',
        (tester) async {
      final attemptACompleter = Completer<WebSocket>();
      final lateSocketA = FakeWebSocket();
      final retrySocketB = FakeWebSocket();
      final events = <LiveEventModel>[];
      final eventSub = wsManager.eventStream.listen(events.add);

      var callIndex = 0;
      WebSocketManager.webSocketConnector = (url, {headers}) {
        callIndex++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (callIndex == 1) {
          return attemptACompleter.future;
        }
        return Future<WebSocket>.value(retrySocketB);
      };

      // Start Attempt A
      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      // Advance test clock to trigger the actual 10-second handshake timeout
      await tester.pump(const Duration(seconds: 9));
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      await tester.pump(const Duration(seconds: 1));
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);
      expect(wsManager.reconnectAttempts, 1);

      // Allow 1-second exponential backoff retry to initiate and complete Attempt B
      await tester.pump(const Duration(seconds: 1));
      expect(connectCalls.length, 2);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(wsManager.reconnectAttempts, 0);
      expect(retrySocketB.isClosed, isFalse);
      expect(retrySocketB.hasListener, isTrue);

      // Now resolve the timed-out Attempt A with a late FakeWebSocket
      attemptACompleter.complete(lateSocketA);
      await tester.pump();

      // Late Attempt A socket must be closed immediately, exactly once, with no listener/frames
      expect(lateSocketA.isClosed, isTrue);
      expect(lateSocketA.closeCallCount, 1);
      expect(lateSocketA.hasListener, isFalse);
      expect(lateSocketA.sentFrames, isEmpty);

      // Retry Attempt B must remain active and uncorrupted
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(retrySocketB.isClosed, isFalse);
      expect(retrySocketB.hasListener, isTrue);
      expect(connectCalls.length, 2);

      // Verify single heartbeat timer on Attempt B and zero duplicate reconnects
      await tester.pump(const Duration(seconds: 15));
      expect(retrySocketB.decodedSentJsonFrames, [
        {'action': 'ping'},
      ]);
      expect(lateSocketA.sentFrames, isEmpty);
      expect(connectCalls.length, 2);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);

      // Verify Attempt B still delivers incoming events (not overwritten by Attempt A)
      retrySocketB.simulateServerJson({
        'topic': 'global',
        'event_type': 'status',
        'data': {'source': 'retry_b'},
      });
      await tester.pump();
      expect(events.length, 1);
      expect(events.first.data['source'], 'retry_b');

      wsManager.disconnect();
      expect(retrySocketB.isClosed, isTrue);
      unawaited(eventSub.cancel());
    });

    testWidgets(
        '6.2 Late error after 10s timeout is isolated without unhandled error or disturbing retry B',
        (tester) async {
      final attemptACompleter = Completer<WebSocket>();
      final retrySocketB = FakeWebSocket();
      final stateTransitions = <WebSocketConnectionState>[];
      final stateSub = wsManager.stateStream.listen(stateTransitions.add);

      var callIndex = 0;
      WebSocketManager.webSocketConnector = (url, {headers}) {
        callIndex++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (callIndex == 1) {
          return attemptACompleter.future;
        }
        return Future<WebSocket>.value(retrySocketB);
      };

      // Start Attempt A and allow its 10-second handshake timeout to fire
      wsManager.connect();
      await tester.pump();
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      await tester.pump(const Duration(seconds: 10));
      expect(wsManager.connectionState, WebSocketConnectionState.reconnecting);
      expect(wsManager.reconnectAttempts, 1);

      // Allow backoff retry Attempt B to connect cleanly
      await tester.pump(const Duration(seconds: 1));
      expect(connectCalls.length, 2);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(wsManager.reconnectAttempts, 0);
      expect(retrySocketB.isClosed, isFalse);
      expect(retrySocketB.hasListener, isTrue);

      stateTransitions.clear();

      // Complete timed-out Attempt A with a controlled test exception
      attemptACompleter.completeError(
        const SocketException('Simulated late handshake timeout failure'),
      );
      await tester.pump();

      // Must produce zero unhandled async errors and zero state disruption
      expect(tester.takeException(), isNull);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(stateTransitions, isEmpty);
      expect(retrySocketB.isClosed, isFalse);
      expect(retrySocketB.hasListener, isTrue);
      expect(connectCalls.length, 2);

      // Advance clock across multiple heartbeat & backoff windows:
      // Attempt B heartbeat continues normally and no duplicate reconnect occurs
      await tester.pump(const Duration(seconds: 15));
      expect(retrySocketB.decodedSentJsonFrames.length, 1);
      expect(retrySocketB.decodedSentJsonFrames.first, {'action': 'ping'});
      expect(connectCalls.length, 2);

      await tester.pump(const Duration(seconds: 30));
      expect(retrySocketB.decodedSentJsonFrames.length, 3);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(stateTransitions, isEmpty);
      expect(connectCalls.length, 2);

      wsManager.disconnect();
      expect(retrySocketB.isClosed, isTrue);
      unawaited(stateSub.cancel());
    });

    testWidgets(
        '6.3 Disconnect followed by connect rejects stale in-flight attempt A and protects attempt B',
        (tester) async {
      final attemptACompleter = Completer<WebSocket>();
      final lateSocketA = FakeWebSocket();
      final socketB = FakeWebSocket();
      final stateTransitions = <WebSocketConnectionState>[];
      final events = <LiveEventModel>[];
      final stateSub = wsManager.stateStream.listen(stateTransitions.add);
      final eventSub = wsManager.eventStream.listen(events.add);

      var callIndex = 0;
      WebSocketManager.webSocketConnector = (url, {headers}) {
        callIndex++;
        connectCalls.add(_RecordedConnectCall(url: url, headers: headers));
        if (callIndex == 1) {
          return attemptACompleter.future;
        }
        return Future<WebSocket>.value(socketB);
      };

      // Start Attempt A (in-flight)
      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 1);
      expect(wsManager.connectionState, WebSocketConnectionState.connecting);

      // Disconnect before Attempt A finishes
      wsManager.disconnect();
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      // Immediately initiate explicit Attempt B and connect cleanly
      wsManager.connect();
      await tester.pump();
      expect(connectCalls.length, 2);
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(socketB.isClosed, isFalse);
      expect(socketB.hasListener, isTrue);

      stateTransitions.clear();

      // Now resolve the superseded Attempt A with a late FakeWebSocket
      attemptACompleter.complete(lateSocketA);
      await tester.pump();

      // Stale Attempt A socket must be closed immediately and exactly once
      expect(lateSocketA.isClosed, isTrue);
      expect(lateSocketA.closeCallCount, 1);
      expect(lateSocketA.hasListener, isFalse);
      expect(lateSocketA.sentFrames, isEmpty);

      // Attempt B must remain connected, open, subscribed, and unaffected
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(stateTransitions, isEmpty);
      expect(socketB.isClosed, isFalse);
      expect(socketB.hasListener, isTrue);
      expect(connectCalls.length, 2);

      // Verify Attempt B heartbeat and stream delivery remain intact
      await tester.pump(const Duration(seconds: 15));
      expect(socketB.decodedSentJsonFrames, [
        {'action': 'ping'},
      ]);
      expect(lateSocketA.sentFrames, isEmpty);

      socketB.simulateServerJson({
        'topic': 'global',
        'event_type': 'status',
        'data': {'source': 'superseding_b'},
      });
      await tester.pump();
      expect(events.length, 1);
      expect(events.first.data['source'], 'superseding_b');

      wsManager.disconnect();
      expect(socketB.isClosed, isTrue);
      unawaited(stateSub.cancel());
      unawaited(eventSub.cancel());
    });
  });
}
