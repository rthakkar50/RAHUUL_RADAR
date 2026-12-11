import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/websocket_manager.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Minimal deterministic in-memory WebSocket for offline STEP 227-B tests.
class _TestWebSocket extends Stream<dynamic> implements WebSocket {
  final StreamController<dynamic> _incoming = StreamController<dynamic>();
  final Completer<void> _done = Completer<void>();
  final List<dynamic> sentFrames = [];
  bool isClosed = false;
  int _readyState = WebSocket.open;

  @override
  Duration? pingInterval;

  @override
  int get readyState => _readyState;

  @override
  String get extensions => '';

  @override
  String? get protocol => null;

  @override
  int? get closeCode => isClosed ? 1000 : null;

  @override
  String? get closeReason => null;

  @override
  Future<void> get done => _done.future;

  @override
  StreamSubscription<dynamic> listen(
    void Function(dynamic event)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) {
    return _incoming.stream.listen(
      onData,
      onError: onError,
      onDone: onDone,
      cancelOnError: cancelOnError,
    );
  }

  @override
  void add(dynamic data) {
    if (!isClosed) {
      sentFrames.add(data);
    }
  }

  @override
  void addUtf8Text(List<int> bytes) => add(utf8.decode(bytes));

  @override
  void addError(Object error, [StackTrace? stackTrace]) {
    if (!_done.isCompleted) {
      _done.completeError(error, stackTrace);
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
    if (isClosed) return;
    isClosed = true;
    _readyState = WebSocket.closed;
    if (!_incoming.isClosed) {
      await _incoming.close();
    }
    if (!_done.isCompleted) {
      _done.complete();
    }
  }

  void simulateServerJson(Map<String, dynamic> payload) {
    if (!_incoming.isClosed) {
      _incoming.add(jsonEncode(payload));
    }
  }

  List<Map<String, dynamic>> get decodedSentJsonFrames => sentFrames
      .whereType<String>()
      .map((raw) => jsonDecode(raw) as Map<String, dynamic>)
      .toList();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late WebSocketManager wsManager;
  late _TestWebSocket fakeSocket;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({
      'radar_trading_api_key': 'step227_test_trading_key',
    });

    final nm = NetworkManager.instance;
    nm.clearCachedTradingKey();
    nm.setEnvForTesting('Production');
    nm.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);

    wsManager = WebSocketManager();
    wsManager.resetForTesting();

    fakeSocket = _TestWebSocket();
    WebSocketManager.webSocketConnector = (url, {headers}) async => fakeSocket;
  });

  tearDown(() {
    wsManager.resetForTesting();
    NetworkManager.instance.clearCachedTradingKey();
    FlutterSecureStorage.setMockInitialValues({});
  });

  Future<void> connectSocket(WidgetTester tester) async {
    wsManager.connect();
    await tester.pump();
    await tester.pump();
    expect(wsManager.connectionState, WebSocketConnectionState.connected);
  }

  group('1. Topic normalization helper', () {
    test('1.1 Trims whitespace and normalizes lowercase and mixed-case symbols', () {
      expect(WebSocketManager.normalizeTopic('  reliance  '), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('InFy'), 'INFY');
      expect(WebSocketManager.normalizeTopic('\tTcs\n'), 'TCS');
      expect(
        WebSocketManager.normalizeTopic(' NSE_INDEX|Nifty 50 '),
        'NSE_INDEX|NIFTY 50',
      );
    });

    test('1.2 Strips .NS and .BO suffixes case-insensitively', () {
      expect(WebSocketManager.normalizeTopic('RELIANCE.NS'), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('reliance.ns'), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('TCS.Bo'), 'TCS');
      expect(WebSocketManager.normalizeTopic('infy.bo'), 'INFY');
    });

    test('1.3 Strips ticker: prefix case-insensitively and handles combined aliases', () {
      expect(WebSocketManager.normalizeTopic('ticker:reliance'), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('TICKER:RELIANCE'), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('Ticker: reliance.ns '), 'RELIANCE');
      expect(WebSocketManager.normalizeTopic('TiCkEr:tcs.bo'), 'TCS');
    });

    test('1.4 Preserves numeric security IDs and normalizes ticker:2885 and 2885.ns', () {
      expect(WebSocketManager.normalizeTopic('2885'), '2885');
      expect(WebSocketManager.normalizeTopic(' 1333 '), '1333');
      expect(WebSocketManager.normalizeTopic('ticker:2885'), '2885');
      expect(WebSocketManager.normalizeTopic('TICKER: 2885 '), '2885');
      expect(WebSocketManager.normalizeTopic('2885.ns'), '2885');
      expect(WebSocketManager.normalizeTopic('2885.BO'), '2885');
    });

    test('1.5 Preserves special topics *, GLOBAL, MARKET, SYSTEM', () {
      expect(WebSocketManager.normalizeTopic('*'), '*');
      expect(WebSocketManager.normalizeTopic(' * '), '*');
      expect(WebSocketManager.normalizeTopic('global'), 'GLOBAL');
      expect(WebSocketManager.normalizeTopic(' GLOBAL '), 'GLOBAL');
      expect(WebSocketManager.normalizeTopic('market'), 'MARKET');
      expect(WebSocketManager.normalizeTopic('Market'), 'MARKET');
      expect(WebSocketManager.normalizeTopic('system'), 'SYSTEM');
      expect(WebSocketManager.normalizeTopic(' SYSTEM '), 'SYSTEM');
    });

    test('1.6 Handles empty, whitespace-only, and degenerate prefix/suffix strings safely', () {
      expect(WebSocketManager.normalizeTopic(''), '');
      expect(WebSocketManager.normalizeTopic('    '), '');
      expect(WebSocketManager.normalizeTopic('ticker:'), '');
      expect(WebSocketManager.normalizeTopic('.ns'), '');
      expect(WebSocketManager.normalizeTopic('ticker: .bo'), '');
    });
  });

  group('2. Subscription state synchronization', () {
    testWidgets('2.1 Original trimmed topics remain in subscribedTopics and outbound frames',
        (tester) async {
      await connectSocket(tester);
      fakeSocket.sentFrames.clear();

      wsManager.subscribe(' reliance.ns ');
      wsManager.subscribe('Ticker:infy');
      wsManager.subscribe('NSE_INDEX|Nifty 50');

      expect(wsManager.subscribedTopics, {
        'reliance.ns',
        'Ticker:infy',
        'NSE_INDEX|Nifty 50',
      });

      expect(fakeSocket.decodedSentJsonFrames, [
        {'action': 'subscribe', 'topics': ['reliance.ns']},
        {'action': 'subscribe', 'topics': ['Ticker:infy']},
        {'action': 'subscribe', 'topics': ['NSE_INDEX|Nifty 50']},
      ]);

      wsManager.disconnect();
    });

    testWidgets('2.2 subscribeAll() preserves outbound topics and enables normalized matching',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      fakeSocket.sentFrames.clear();

      wsManager.subscribeAll([' reliance.ns ', '  ', 'ticker:TCS', '2885']);

      expect(wsManager.subscribedTopics, {'reliance.ns', 'ticker:TCS', '2885'});
      expect(fakeSocket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['reliance.ns', 'ticker:TCS', '2885'],
        },
      ]);

      wsManager.pushEvent(LiveEventModel(
        topic: 'TCS',
        eventType: 'tick',
        data: const {'symbol': 'TCS', 'last_price': 3920.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'security_id': '2885'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.map((e) => e.topic).toList(), ['TCS', 'RELIANCE']);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('2.3 unsubscribe() removes case-matching topics without removing distinct aliases',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('reliance');
      wsManager.subscribe('RELIANCE.NS');
      fakeSocket.sentFrames.clear();

      // Removing 'RELIANCE' removes lowercase 'reliance' while keeping 'RELIANCE.NS' active
      wsManager.unsubscribe('RELIANCE');
      expect(wsManager.subscribedTopics, {'RELIANCE.NS'});
      expect(fakeSocket.decodedSentJsonFrames, [
        {'action': 'unsubscribe', 'topics': ['RELIANCE']},
      ]);

      // Ticks for RELIANCE still arrive via active 'RELIANCE.NS' alias
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'last_price': 2950.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events.length, 1);

      // Removing final alias stops RELIANCE delivery
      wsManager.unsubscribe('reliance.ns');
      expect(wsManager.subscribedTopics, isEmpty);

      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'last_price': 2955.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events.length, 1);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });

  group('3. Tick event candidate matching', () {
    testWidgets('3.1 Alias subscriptions match normalized backend event.topic case-insensitively',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);

      for (final subscriptionTopic in [
        'reliance',
        'RELIANCE.NS',
        'Reliance.Bo',
        'ticker:RELIANCE',
        'TICKER: reliance.ns',
      ]) {
        wsManager.resetForTesting();
        WebSocketManager.webSocketConnector = (url, {headers}) async => _TestWebSocket();
        wsManager.subscribe(subscriptionTopic);
        wsManager.connect();
        await tester.pump();
        await tester.pump();

        wsManager.pushEvent(LiveEventModel(
          topic: 'RELIANCE',
          eventType: 'tick',
          data: const {'symbol': 'RELIANCE', 'last_price': 2980.0},
          timestamp: DateTime.utc(2026, 11, 12),
        ));
        await tester.pump();
      }

      expect(events.length, 5);
      expect(events.every((e) => e.topic == 'RELIANCE'), isTrue);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('3.2 Numeric security ID subscription matches via data.security_id even when topic is symbol',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('2885');

      // Backend emits primary symbol topic while carrying numeric security_id in data
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {
          'symbol': 'RELIANCE',
          'security_id': '2885',
          'last_price': 2990.5,
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));

      // Also verify numeric int security_id in data
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {
          'symbol': 'RELIANCE',
          'security_id': 2885,
          'last_price': 2991.0,
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 2);
      expect(events.map((e) => e.data['last_price']).toList(), [2990.5, 2991.0]);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('3.3 Tick matches via normalized data.symbol and filters out unrelated symbols/IDs',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('INFY');

      // Topic differs slightly or is empty fallback while data.symbol identifies normalized INFY.NS
      wsManager.pushEvent(LiveEventModel(
        topic: '1594',
        eventType: 'tick',
        data: const {
          'symbol': 'infy.ns',
          'security_id': '1594',
          'last_price': 1850.0,
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));

      // Unrelated symbol and security ID must be filtered out
      wsManager.pushEvent(LiveEventModel(
        topic: 'TCS',
        eventType: 'tick',
        data: const {
          'symbol': 'TCS',
          'security_id': '11536',
          'last_price': 3900.0,
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 1);
      expect(events.first.data['symbol'], 'infy.ns');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('3.4 data.symbol and data.security_id matching applies only to tick events',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('2885');

      // Non-tick control/notice event referencing symbol/security_id in data must NOT match on data fields
      wsManager.pushEvent(LiveEventModel(
        topic: 'admin_audit',
        eventType: 'control_notice',
        data: const {
          'symbol': 'RELIANCE',
          'security_id': '2885',
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));

      // Actual tick event with matching symbol/security_id DOES match
      wsManager.pushEvent(LiveEventModel(
        topic: 'UNMAPPED',
        eventType: 'tick',
        data: const {
          'symbol': 'RELIANCE',
          'security_id': '2885',
          'last_price': 2999.0,
        },
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 1);
      expect(events.first.eventType, 'tick');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });

  group('4. System, global, wildcard, and MARKET behavior', () {
    testWidgets('4.1 SYSTEM subscriber receives broker_status with topic system',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('system');

      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'CONNECTED', 'broker': 'paytm'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 1);
      expect(events.first.eventType, 'broker_status');
      expect(events.first.topic, 'system');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('4.2 GLOBAL subscriber receives broker_status/system and general events',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('global');

      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'DISCONNECTED', 'broker': 'paytm'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'last_price': 2940.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 2);
      expect(events.map((e) => e.eventType).toList(), ['broker_status', 'tick']);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('4.3 Wildcard (*) receives all eligible non-control events',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('*');

      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'CONNECTED'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'last_price': 2945.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'alerts',
        eventType: 'status',
        data: const {'ok': true},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 3);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('4.4 Ticker-only subscriber rejects broker_status and unrelated control events while keeping global notices',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('RELIANCE');

      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'DISCONNECTED'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'internal_control',
        eventType: 'control',
        data: const {'cmd': 'reload'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      // Legacy non-broker_status 'global' broadcast contract remains open
      wsManager.pushEvent(LiveEventModel(
        topic: 'global',
        eventType: 'notice',
        data: const {'msg': 'market open'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 1);
      expect(events.first.topic, 'global');
      expect(events.first.eventType, 'notice');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });

    testWidgets('4.5 MARKET subscriber receives tick events and market-topic events without system/control leaks',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      await connectSocket(tester);
      wsManager.subscribe('market');

      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'last_price': 2950.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'market',
        eventType: 'summary',
        data: const {'advances': 35},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      // broker_status and unrelated control events must NOT be delivered to MARKET-only client
      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'DISCONNECTED'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'internal_control',
        eventType: 'control',
        data: const {'cmd': 'noop'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events.length, 2);
      expect(events.map((e) => e.topic).toList(), ['RELIANCE', 'market']);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });

  group('5. Connection and delivery safety', () {
    testWidgets('5.1 Disconnected client never receives events even when subscribed',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      wsManager.subscribe('RELIANCE.NS');
      wsManager.subscribe('system');
      expect(wsManager.connectionState, WebSocketConnectionState.disconnected);

      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'security_id': '2885'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      wsManager.pushEvent(LiveEventModel(
        topic: 'system',
        eventType: 'broker_status',
        data: const {'status': 'CONNECTED'},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();

      expect(events, isEmpty);
      unawaited(sub.cancel());
    });

    testWidgets('5.2 Closed eventStream after dispose() emits nothing and pushEvent does not throw',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      wsManager.subscribe('RELIANCE');
      await connectSocket(tester);

      wsManager.dispose();
      await tester.pump();

      expect(
        () => wsManager.pushEvent(LiveEventModel(
          topic: 'RELIANCE',
          eventType: 'tick',
          data: const {'last_price': 2960.0},
          timestamp: DateTime.utc(2026, 11, 12),
        )),
        returnsNormally,
      );
      await tester.pump();

      expect(events, isEmpty);
      unawaited(sub.cancel());
    });

    testWidgets('5.3 End-to-end wire JSON decoding filters control frames and delivers matched backend payloads',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      wsManager.subscribe('2885');
      wsManager.subscribe('tcs.ns');
      wsManager.subscribe('SYSTEM');
      await connectSocket(tester);

      // Control frames must never leak into eventStream
      fakeSocket.simulateServerJson({'event_type': 'connected', 'message': 'ok'});
      fakeSocket.simulateServerJson({'event_type': 'pong', 'timestamp': '2026-11-12T10:15:00Z'});
      fakeSocket.simulateServerJson({'event_type': 'subscribed', 'topics': ['2885', 'tcs.ns', 'SYSTEM']});
      fakeSocket.simulateServerJson({'event_type': 'error', 'message': 'ignored'});

      // Matched tick via numeric security_id
      fakeSocket.simulateServerJson({
        'topic': 'RELIANCE',
        'event_type': 'tick',
        'data': {
          'symbol': 'RELIANCE',
          'security_id': '2885',
          'last_price': 3001.25,
          'volume': 1200,
        },
        'timestamp': '2026-11-12T10:15:01Z',
      });

      // Matched tick via alias (.NS -> TCS)
      fakeSocket.simulateServerJson({
        'topic': 'TCS',
        'event_type': 'tick',
        'data': {
          'symbol': 'TCS',
          'security_id': '11536',
          'last_price': 3950.5,
          'volume': 800,
        },
        'timestamp': '2026-11-12T10:15:02Z',
      });

      // Matched broker_status via SYSTEM
      fakeSocket.simulateServerJson({
        'topic': 'system',
        'event_type': 'broker_status',
        'data': {'status': 'CONNECTED', 'broker': 'paytm'},
        'timestamp': '2026-11-12T10:15:03Z',
      });

      // Unsubscribed tick must be filtered out
      fakeSocket.simulateServerJson({
        'topic': 'INFY',
        'event_type': 'tick',
        'data': {'symbol': 'INFY', 'security_id': '1594', 'last_price': 1800.0},
        'timestamp': '2026-11-12T10:15:04Z',
      });

      await tester.pump();

      expect(events.length, 3);
      expect(events[0].topic, 'RELIANCE');
      expect(events[0].data['last_price'], 3001.25);
      expect(events[1].topic, 'TCS');
      expect(events[1].data['security_id'], '11536');
      expect(events[2].topic, 'system');
      expect(events[2].eventType, 'broker_status');
      expect(events[2].data['status'], 'CONNECTED');

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });
}
