import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/websocket_manager.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Deterministic in-memory WebSocket helper mirroring FakeWebSocket for STEP 227-D.
class _FakeDupWebSocket extends Stream<dynamic> implements WebSocket {
  final StreamController<dynamic> _incoming = StreamController<dynamic>();
  final Completer<void> _done = Completer<void>();
  final List<dynamic> sentFrames = [];
  bool isClosed = false;
  int _readyState = WebSocket.open;
  int? _closeCode;
  String? _closeReason;

  @override
  Duration? pingInterval;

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
    if (isClosed) {
      throw StateError('Cannot send frame on closed _FakeDupWebSocket');
    }
    sentFrames.add(data);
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
    _closeCode = code;
    _closeReason = reason;
    if (!_incoming.isClosed) {
      await _incoming.close();
    }
    if (!_done.isCompleted) {
      _done.complete();
    }
  }

  Future<void> simulateServerClose([int? code = 1000, String? reason]) async {
    await close(code, reason);
  }

  List<Map<String, dynamic>> get decodedSentJsonFrames => sentFrames
      .whereType<String>()
      .map((raw) => jsonDecode(raw) as Map<String, dynamic>)
      .toList();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late WebSocketManager wsManager;
  late List<_FakeDupWebSocket> createdSockets;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({
      'radar_trading_api_key': 'step227d_trading_key',
    });

    final nm = NetworkManager.instance;
    nm.clearCachedTradingKey();
    nm.setEnvForTesting('Production');
    nm.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);

    wsManager = WebSocketManager();
    wsManager.resetForTesting();

    createdSockets = [];
    WebSocketManager.webSocketConnector = (url, {headers}) async {
      final ws = _FakeDupWebSocket();
      createdSockets.add(ws);
      return ws;
    };
  });

  tearDown(() {
    wsManager.resetForTesting();
    NetworkManager.instance.clearCachedTradingKey();
    FlutterSecureStorage.setMockInitialValues({});
  });

  Future<_FakeDupWebSocket> connectSocket(WidgetTester tester) async {
    wsManager.connect();
    await tester.pump();
    await tester.pump();
    expect(wsManager.connectionState, WebSocketConnectionState.connected);
    return createdSockets.last;
  }

  group('1. Connected duplicate subscribe suppression', () {
    testWidgets('1.1 Repeated subscribe with identical identifier emits only one outbound frame',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('  RELIANCE  ');

      expect(wsManager.subscribedTopics, {'RELIANCE'});
      expect(socket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE'],
        },
      ]);

      wsManager.disconnect();
    });

    testWidgets('1.2 Repeated subscribe with different casing suppresses duplicate and preserves first casing',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('reliance');
      wsManager.subscribe('ReLiAnCe');

      expect(wsManager.subscribedTopics.length, 1);
      expect(wsManager.subscribedTopics, {'RELIANCE'});
      expect(socket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE'],
        },
      ]);

      wsManager.disconnect();
    });
  });

  group('2. Connected subscribeAll() deduplication', () {
    testWidgets('2.1 Intra-batch casing duplicates transmit only first occurrence of each identifier',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribeAll([
        'RELIANCE',
        'reliance',
        'ReLiAnCe',
        'tcs.ns',
        'TCS.NS',
        '  2885  ',
        '2885',
      ]);

      expect(wsManager.subscribedTopics, {'RELIANCE', 'tcs.ns', '2885'});
      expect(socket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE', 'tcs.ns', '2885'],
        },
      ]);

      wsManager.disconnect();
    });

    testWidgets('2.2 Overlapping subscribeAll sends only genuinely new identifiers',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('RELIANCE');
      socket.sentFrames.clear();

      wsManager.subscribeAll(['RELIANCE', 'reliance', 'TCS', 'INFY']);

      expect(wsManager.subscribedTopics, {'RELIANCE', 'TCS', 'INFY'});
      expect(socket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['TCS', 'INFY'],
        },
      ]);

      wsManager.disconnect();
    });

    testWidgets('2.3 subscribeAll with no new topics or empty/whitespace batch emits zero frames',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('RELIANCE');
      socket.sentFrames.clear();

      wsManager.subscribeAll(['RELIANCE', 'reliance', '  RELIANCE  ']);
      wsManager.subscribeAll([]);
      wsManager.subscribeAll(['   ', '\t', '\n']);

      expect(socket.sentFrames, isEmpty);
      expect(wsManager.subscribedTopics, {'RELIANCE'});

      wsManager.disconnect();
    });
  });

  group('3. Duplicate unsubscribe suppression', () {
    testWidgets('3.1 Unsubscribing never-subscribed or blank topic emits zero frames',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('RELIANCE');
      socket.sentFrames.clear();

      wsManager.unsubscribe('INFY');
      wsManager.unsubscribe('');
      wsManager.unsubscribe('   ');

      expect(socket.sentFrames, isEmpty);
      expect(wsManager.subscribedTopics, {'RELIANCE'});

      wsManager.disconnect();
    });

    testWidgets('3.2 Repeated unsubscribe suppresses second frame and leaves distinct aliases active',
        (tester) async {
      final socket = await connectSocket(tester);

      wsManager.subscribe('reliance');
      wsManager.subscribe('RELIANCE.NS');
      socket.sentFrames.clear();

      // First unsubscribe removes lowercase 'reliance' via case-insensitive match
      wsManager.unsubscribe('RELIANCE');
      expect(wsManager.subscribedTopics, {'RELIANCE.NS'});
      expect(socket.decodedSentJsonFrames, [
        {
          'action': 'unsubscribe',
          'topics': ['RELIANCE'],
        },
      ]);

      // Repeating unsubscribe emits nothing further and keeps RELIANCE.NS untouched
      wsManager.unsubscribe('RELIANCE');
      wsManager.unsubscribe('reliance');
      expect(socket.decodedSentJsonFrames.length, 1);
      expect(wsManager.subscribedTopics, {'RELIANCE.NS'});

      wsManager.disconnect();
    });
  });

  group('4. Distinct alias independence', () {
    testWidgets('4.1 Distinct aliases remain independently subscribable and unsubscribable while duplicate casing is suppressed',
        (tester) async {
      final socket = await connectSocket(tester);

      final distinctAliases = [
        'RELIANCE',
        'RELIANCE.NS',
        'RELIANCE.BO',
        'ticker:RELIANCE',
        '2885',
      ];
      for (final alias in distinctAliases) {
        wsManager.subscribe(alias);
      }

      // Same aliases with different casing must be suppressed
      wsManager.subscribe('reliance');
      wsManager.subscribe('reliance.ns');
      wsManager.subscribe('reliance.bo');
      wsManager.subscribe('TICKER:reliance');

      expect(wsManager.subscribedTopics, distinctAliases.toSet());
      expect(socket.decodedSentJsonFrames, [
        {'action': 'subscribe', 'topics': ['RELIANCE']},
        {'action': 'subscribe', 'topics': ['RELIANCE.NS']},
        {'action': 'subscribe', 'topics': ['RELIANCE.BO']},
        {'action': 'subscribe', 'topics': ['ticker:RELIANCE']},
        {'action': 'subscribe', 'topics': ['2885']},
      ]);

      socket.sentFrames.clear();

      // Removing one alias sends only that requested identifier and leaves others intact
      wsManager.unsubscribe('RELIANCE.NS');
      wsManager.unsubscribe('ticker:RELIANCE');
      expect(wsManager.subscribedTopics, {'RELIANCE', 'RELIANCE.BO', '2885'});
      expect(socket.decodedSentJsonFrames, [
        {'action': 'unsubscribe', 'topics': ['RELIANCE.NS']},
        {'action': 'unsubscribe', 'topics': ['ticker:RELIANCE']},
      ]);

      wsManager.disconnect();
    });
  });

  group('5. Reconnect restoration deduplication', () {
    testWidgets('5.1 Reconnect restores each active original identifier once without casing duplicates',
        (tester) async {
      final firstSocket = await connectSocket(tester);

      wsManager.subscribeAll([
        'RELIANCE',
        'reliance',
        'RELIANCE.NS',
        'reliance.ns',
        '2885',
      ]);
      expect(firstSocket.decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE', 'RELIANCE.NS', '2885'],
        },
      ]);

      // Drop and wait 1s reconnect backoff
      await firstSocket.simulateServerClose();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(wsManager.connectionState, WebSocketConnectionState.connected);
      expect(createdSockets.length, 2);

      expect(createdSockets[1].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE', 'RELIANCE.NS', '2885'],
        },
      ]);

      wsManager.disconnect();
    });

    testWidgets('5.2 Multiple consecutive reconnects restore cleanly without accumulating duplicates',
        (tester) async {
      final s1 = await connectSocket(tester);
      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('RELIANCE.NS');
      wsManager.subscribe('reliance'); // suppressed

      // Drop #1 -> reconnect #1 (s2)
      await s1.simulateServerClose();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(createdSockets.length, 2);
      expect(createdSockets[1].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE', 'RELIANCE.NS'],
        },
      ]);

      // Unsubscribe one alias while connected on s2, then drop #2 -> reconnect #2 (s3)
      wsManager.unsubscribe('RELIANCE');
      await createdSockets[1].simulateServerClose();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(createdSockets.length, 3);
      expect(createdSockets[2].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE.NS'],
        },
      ]);

      // Drop #3 without modifying topics -> reconnect #3 (s4) restores same single item once
      await createdSockets[2].simulateServerClose();
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(createdSockets.length, 4);
      expect(createdSockets[3].decodedSentJsonFrames, [
        {
          'action': 'subscribe',
          'topics': ['RELIANCE.NS'],
        },
      ]);

      wsManager.disconnect();
    });
  });

  group('6. State synchronization & normalized tick matching', () {
    testWidgets('6.1 Tick delivery and normalized matching remain consistent after duplicate suppression and alias removal',
        (tester) async {
      final events = <LiveEventModel>[];
      final sub = wsManager.eventStream.listen(events.add);

      final socket = await connectSocket(tester);
      wsManager.subscribe('RELIANCE');
      wsManager.subscribe('reliance'); // suppressed duplicate
      wsManager.subscribe('reliance.ns'); // distinct alias

      expect(wsManager.subscribedTopics, {'RELIANCE', 'reliance.ns'});
      expect(socket.decodedSentJsonFrames.length, 2);

      // Tick arrives while both active
      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'security_id': '2885', 'last_price': 2950.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events.length, 1);

      // Remove 'RELIANCE'; 'reliance.ns' keeps normalized matching alive
      wsManager.unsubscribe('RELIANCE');
      expect(wsManager.subscribedTopics, {'reliance.ns'});

      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'security_id': '2885', 'last_price': 2955.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events.length, 2);

      // Remove final alias, repeat unsubscribe (suppressed), verify tick stops delivering
      wsManager.unsubscribe('RELIANCE.NS');
      wsManager.unsubscribe('reliance.ns');
      expect(wsManager.subscribedTopics, isEmpty);

      wsManager.pushEvent(LiveEventModel(
        topic: 'RELIANCE',
        eventType: 'tick',
        data: const {'symbol': 'RELIANCE', 'security_id': '2885', 'last_price': 2960.0},
        timestamp: DateTime.utc(2026, 11, 12),
      ));
      await tester.pump();
      expect(events.length, 2);

      wsManager.disconnect();
      unawaited(sub.cancel());
    });
  });
}
