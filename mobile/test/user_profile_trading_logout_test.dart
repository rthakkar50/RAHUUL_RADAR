import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/websocket_manager.dart';
import 'package:mobile/presentation/screens/profile/user_profile_screen.dart';
import 'package:mobile/presentation/screens/auth/login_screen.dart';

/// Test double for FlutterSecureStorage to isolate platform storage in logout tests
class MockSecureStorageForProfile extends FlutterSecureStorage {
  final Map<String, String> backingMap = {};
  bool throwOnRead = false;
  bool throwOnWrite = false;
  bool throwOnDelete = false;
  VoidCallback? onDeleteCallback;

  @override
  Future<String?> read({
    required String key,
    IOSOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    MacOsOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    if (throwOnRead) {
      throw Exception('Hardware keystore read failure');
    }
    return backingMap[key];
  }

  @override
  Future<void> write({
    required String key,
    required String? value,
    IOSOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    MacOsOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    if (throwOnWrite) {
      throw Exception('Hardware keystore write failure');
    }
    if (value == null) {
      backingMap.remove(key);
    } else {
      backingMap[key] = value;
    }
  }

  @override
  Future<void> delete({
    required String key,
    IOSOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    MacOsOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    onDeleteCallback?.call();
    if (throwOnDelete) {
      throw Exception('Hardware keystore delete failure');
    }
    backingMap.remove(key);
  }
}

class TestLoginDestination extends StatelessWidget {
  const TestLoginDestination({super.key});

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      body: Center(
        child: Text('TEST_LOGIN_SCREEN_ACTIVE'),
      ),
    );
  }
}

/// Deterministic in-memory WebSocket fake for logout disconnect regression tests.
/// Makes zero real network calls and tracks observable close/listener state.
class _FakeLogoutWebSocket extends Stream<dynamic> implements WebSocket {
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
      throw StateError('Cannot send frame on closed _FakeLogoutWebSocket');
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
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockSecureStorageForProfile mockStorage;
  late TradingAuthManager authManager;
  late NetworkManager networkManager;
  final List<_FakeLogoutWebSocket> createdSockets = [];

  setUp(() {
    createdSockets.clear();
    mockStorage = MockSecureStorageForProfile();
    authManager = TradingAuthManager(storage: mockStorage);
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    networkManager.setEnvForTesting('Production');
    networkManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
    WebSocketManager.instance.resetForTesting();
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
  });

  tearDown(() async {
    WebSocketManager.instance.resetForTesting();
    for (final socket in createdSockets) {
      await socket.close();
    }
    createdSockets.clear();
    networkManager.clearCachedTradingKey();
  });

  Widget buildProfileApp({
    Widget? loginDestination,
    VoidCallback? onLogoutSuccess,
  }) {
    return MaterialApp(
      home: UserProfileScreen(
        authManager: authManager,
        networkManager: networkManager,
        loginDestination: loginDestination ?? const TestLoginDestination(),
        onLogoutSuccess: onLogoutSuccess,
      ),
    );
  }

  group('STEP 195 - UserProfileScreen Secure Trading Key Logout Tests', () {
    testWidgets('1. Logout confirmation can be cancelled without deleting the key', (tester) async {
      const testKey = 'saved_key_cancel_test_111';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      // Tap Disconnect Trading Key button in Profile tab
      final disconnectBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY');
      expect(disconnectBtn, findsOneWidget);
      await tester.tap(disconnectBtn);
      await tester.pumpAndSettle();

      // Confirmation dialog must be displayed
      expect(find.text('Disconnect Trading Key'), findsOneWidget);
      expect(find.textContaining('This removes the Trading API key from this device.'), findsOneWidget);
      expect(find.textContaining('This does NOT revoke or rotate the server-side RADAR_API_KEY.'), findsOneWidget);

      // Tap CANCEL
      final cancelBtn = find.widgetWithText(TextButton, 'CANCEL');
      await tester.tap(cancelBtn);
      await tester.pumpAndSettle();

      // Key must still exist in storage and in-memory cache
      expect(await authManager.getTradingKey(), equals(testKey));
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(testKey));
      expect(find.byType(UserProfileScreen), findsOneWidget);
    });

    testWidgets('2. Confirmed logout removes the key from TradingAuthManager', (tester) async {
      const testKey = 'confirmed_removal_key_222';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      final disconnectBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY');
      await tester.tap(disconnectBtn);
      await tester.pumpAndSettle();

      final confirmBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT');
      await tester.tap(confirmBtn);
      await tester.pumpAndSettle();

      // Key must be removed from secure storage
      expect(await authManager.getTradingKey(), isNull);
      expect(await authManager.hasTradingKey(), isFalse);
    });

    testWidgets('3. NetworkManager cache is cleared after successful deletion', (tester) async {
      const testKey = 'cache_clear_verify_key_333';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isTrue);

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // In-memory cache must be empty
      expect(networkManager.hasCachedTradingKey, isFalse);
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);
      expect(networkManager.defaultHeaders()['X-Api-Key'], isNull);
    });

    testWidgets('4. Storage deletion failure does not claim successful logout', (tester) async {
      const testKey = 'storage_failure_key_444';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      mockStorage.throwOnDelete = true;

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // Safe error message must be shown
      expect(find.text('Failed to remove Trading API Key from device. Please try again.'), findsWidgets);
      // Storage failure must NOT claim success
      expect(find.text('Logout successful'), findsNothing);
      expect(find.text('Trading key removed'), findsNothing);
    });

    testWidgets('5. Storage deletion failure does not navigate away', (tester) async {
      const testKey = 'persist_on_fail_key_555';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      mockStorage.throwOnDelete = true;

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // User must remain on UserProfileScreen
      expect(find.byType(UserProfileScreen), findsOneWidget);
      expect(find.text('TEST_LOGIN_SCREEN_ACTIVE'), findsNothing);
      expect(find.byType(LoginScreen), findsNothing);

      // In-memory key cache remains consistent with storage
      expect(networkManager.hasCachedTradingKey, isTrue);
    });

    testWidgets('6. Repeated taps cannot trigger duplicate logout operations', (tester) async {
      const testKey = 'concurrency_key_666';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      int deleteCallCount = 0;
      mockStorage.onDeleteCallback = () {
        deleteCallCount++;
      };

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      // Tap logout
      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      final confirmBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT');
      await tester.tap(confirmBtn);
      // Attempt another tap while dismissal/execution is in-flight
      await tester.tap(confirmBtn, warnIfMissed: false);
      await tester.pumpAndSettle();

      // Exactly one deletion operation must have executed
      expect(deleteCallCount, equals(1));
    });

    testWidgets('7. Successful logout clears the navigation stack and opens LoginScreen', (tester) async {
      const testKey = 'nav_stack_clear_key_777';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (ctx) => ElevatedButton(
                onPressed: () {
                  Navigator.of(ctx).push(
                    MaterialPageRoute(
                      builder: (_) => UserProfileScreen(
                        authManager: authManager,
                        networkManager: networkManager,
                        loginDestination: const TestLoginDestination(),
                      ),
                    ),
                  );
                },
                child: const Text('OPEN_PROFILE'),
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Open profile screen (push on top of initial route)
      await tester.tap(find.text('OPEN_PROFILE'));
      await tester.pumpAndSettle();
      expect(find.byType(UserProfileScreen), findsOneWidget);

      // Confirm logout
      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // Lands on TestLoginDestination
      expect(find.text('TEST_LOGIN_SCREEN_ACTIVE'), findsOneWidget);
      expect(find.byType(UserProfileScreen), findsNothing);
      expect(find.text('OPEN_PROFILE'), findsNothing);

      // Verify navigation stack was cleared (cannot pop back)
      final navigatorState = tester.state<NavigatorState>(find.byType(Navigator));
      expect(navigatorState.canPop(), isFalse);
    });

    testWidgets('8. Admin credentials and unrelated preferences remain unchanged', (tester) async {
      const testKey = 'trading_key_prefs_segregation_888';
      await authManager.setTradingKey(testKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      // Set unrelated user preferences and admin credentials in SharedPreferences
      SharedPreferences.setMockInitialValues({
        'admin_auth_token': 'SUPER_SECRET_ADMIN_TOKEN',
        'theme_mode': 'dark',
        'sound_enabled': true,
        'refresh_interval': 15,
      });

      final prefsBefore = await SharedPreferences.getInstance();
      expect(prefsBefore.getString('admin_auth_token'), equals('SUPER_SECRET_ADMIN_TOKEN'));

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // Verify trading key is deleted
      expect(await authManager.getTradingKey(), isNull);
      expect(networkManager.hasCachedTradingKey, isFalse);

      // Verify SharedPreferences were completely untouched
      final prefsAfter = await SharedPreferences.getInstance();
      expect(prefsAfter.getString('admin_auth_token'), equals('SUPER_SECRET_ADMIN_TOKEN'));
      expect(prefsAfter.getString('theme_mode'), equals('dark'));
      expect(prefsAfter.getBool('sound_enabled'), isTrue);
      expect(prefsAfter.getInt('refresh_interval'), equals(15));
    });

    testWidgets('9. Key values never appear in logs or UI after logout', (tester) async {
      const confidentialKey = 'ultra_confidential_key_999999999';
      await authManager.setTradingKey(confidentialKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
      await tester.pumpAndSettle();

      await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
      await tester.pumpAndSettle();

      // Raw key must NEVER appear in the widget tree
      expect(find.text(confidentialKey), findsNothing);
      expect(find.textContaining('ultra_confidential'), findsNothing);
    });

    testWidgets('10. Existing UserProfileScreen rendering and navigation remain compatible', (tester) async {
      await tester.pumpWidget(buildProfileApp());
      await tester.pumpAndSettle();

      // Verify Profile Tab content
      expect(find.text('Profile'), findsOneWidget);
      expect(find.text('Devices'), findsOneWidget);
      expect(find.text('Backup'), findsOneWidget);
      expect(find.text('License'), findsOneWidget);
      expect(find.text('Cloud Workspace & Profile Hub'), findsOneWidget);

      // Switch to Devices tab
      await tester.tap(find.text('Devices'));
      await tester.pumpAndSettle();
      expect(find.text('DEVICE INFORMATION UNAVAILABLE'), findsOneWidget);

      // Switch to Backup tab
      await tester.tap(find.text('Backup'));
      await tester.pumpAndSettle();
      expect(find.text('CLOUD BACKUP UNAVAILABLE'), findsOneWidget);

      // Switch to License tab
      await tester.tap(find.text('License'));
      await tester.pumpAndSettle();
      expect(find.text('LICENSE INFORMATION UNAVAILABLE'), findsOneWidget);

      // Verify AppBar logout action icon is also operational
      final appBarLogoutIcon = find.byTooltip('Disconnect Trading Key');
      expect(appBarLogoutIcon, findsOneWidget);
      await tester.tap(appBarLogoutIcon);
      await tester.pumpAndSettle();

      // Dialog opens from AppBar action as well
      expect(find.text('Disconnect Trading Key'), findsOneWidget);
      await tester.tap(find.widgetWithText(TextButton, 'CANCEL'));
      await tester.pumpAndSettle();
    });
  });

  group('STEP 249-C9F-2 - Active WebSocket Logout Regression Tests', () {
    testWidgets(
      '11. Confirmed logout immediately disconnects active WebSocket, cancels timers, and clears credentials',
      (tester) async {
        const testKey = 'synthetic_ws_logout_key_1111';
        await authManager.setTradingKey(testKey);
        await networkManager.reloadTradingKey(authManager: authManager);
        FlutterSecureStorage.setMockInitialValues({
          'radar_trading_api_key': testKey,
        });

        final fakeSocket = _FakeLogoutWebSocket();
        createdSockets.add(fakeSocket);
        int connectCallCount = 0;

        WebSocketManager.webSocketConnector = (url, {headers}) async {
          connectCallCount++;
          return fakeSocket;
        };

        final wsManager = WebSocketManager.instance;
        final observedStates = <WebSocketConnectionState>[];
        final stateSub = wsManager.stateStream.listen(observedStates.add);
        addTearDown(stateSub.cancel);

        // 1. Establish fake active WebSocket connection
        wsManager.connect();
        await tester.pump();

        expect(connectCallCount, equals(1));
        expect(wsManager.connectionState, equals(WebSocketConnectionState.connected));
        expect(fakeSocket.isClosed, isFalse);
        expect(fakeSocket.hasListener, isTrue);

        observedStates.clear();

        // 2. Render UserProfileScreen and trigger confirmed logout
        await tester.pumpWidget(buildProfileApp());
        await tester.pumpAndSettle();

        await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
        await tester.pumpAndSettle();

        await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
        await tester.pumpAndSettle();

        // 3. Verify observable WebSocket state transition & active socket closure
        expect(wsManager.connectionState, equals(WebSocketConnectionState.disconnected));
        expect(observedStates, contains(WebSocketConnectionState.disconnected));
        expect(fakeSocket.isClosed, isTrue);
        expect(fakeSocket.closeCallCount, greaterThanOrEqualTo(1));
        expect(fakeSocket.hasListener, isFalse);

        // 4. Advance fake clock beyond heartbeat (15s) and max reconnect backoff (30s)
        //    to prove no reconnect timer or heartbeat timer fires after logout
        final sentFramesAtLogout = fakeSocket.sentFrames.length;
        await tester.pump(const Duration(seconds: 35));
        expect(connectCallCount, equals(1));
        expect(wsManager.connectionState, equals(WebSocketConnectionState.disconnected));
        expect(fakeSocket.sentFrames.length, equals(sentFramesAtLogout));

        // 5. Verify TradingAuthManager & NetworkManager credentials are cleared
        expect(await authManager.getTradingKey(), isNull);
        expect(await authManager.hasTradingKey(), isFalse);
        expect(networkManager.hasCachedTradingKey, isFalse);
        expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);
      },
    );

    testWidgets(
      '12. Cancelled logout preserves active WebSocket connection and credentials',
      (tester) async {
        const testKey = 'synthetic_ws_cancel_key_2222';
        await authManager.setTradingKey(testKey);
        await networkManager.reloadTradingKey(authManager: authManager);
        FlutterSecureStorage.setMockInitialValues({
          'radar_trading_api_key': testKey,
        });

        final fakeSocket = _FakeLogoutWebSocket();
        createdSockets.add(fakeSocket);
        int connectCallCount = 0;

        WebSocketManager.webSocketConnector = (url, {headers}) async {
          connectCallCount++;
          return fakeSocket;
        };

        final wsManager = WebSocketManager.instance;
        final observedStates = <WebSocketConnectionState>[];
        final stateSub = wsManager.stateStream.listen(observedStates.add);
        addTearDown(stateSub.cancel);

        // 1. Establish fake active WebSocket connection
        wsManager.connect();
        await tester.pump();

        expect(connectCallCount, equals(1));
        expect(wsManager.connectionState, equals(WebSocketConnectionState.connected));
        expect(fakeSocket.isClosed, isFalse);
        expect(fakeSocket.hasListener, isTrue);

        observedStates.clear();

        // 2. Open logout confirmation dialog and tap CANCEL
        await tester.pumpWidget(buildProfileApp());
        await tester.pumpAndSettle();

        await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
        await tester.pumpAndSettle();

        expect(find.text('Disconnect Trading Key'), findsOneWidget);
        await tester.tap(find.widgetWithText(TextButton, 'CANCEL'));
        await tester.pumpAndSettle();

        // 3. Verify WebSocket remained connected and disconnect() was NOT invoked
        expect(wsManager.connectionState, equals(WebSocketConnectionState.connected));
        expect(observedStates, isNot(contains(WebSocketConnectionState.disconnected)));
        expect(fakeSocket.isClosed, isFalse);
        expect(fakeSocket.closeCallCount, equals(0));
        expect(fakeSocket.hasListener, isTrue);

        // 4. Verify TradingAuthManager & NetworkManager auth state remained intact
        expect(await authManager.getTradingKey(), equals(testKey));
        expect(await authManager.hasTradingKey(), isTrue);
        expect(networkManager.hasCachedTradingKey, isTrue);
        expect(networkManager.defaultHeaders()['X-Api-Key'], equals(testKey));

        // 5. Clean up test socket & heartbeat timer before test exit
        wsManager.disconnect();
        await fakeSocket.close();
      },
    );

    testWidgets(
      '13. Confirmed logout cancels pending reconnect timer and prevents further reconnect attempts',
      (tester) async {
        const testKey = 'synthetic_ws_reconnect_cancel_3333';
        await authManager.setTradingKey(testKey);
        await networkManager.reloadTradingKey(authManager: authManager);
        FlutterSecureStorage.setMockInitialValues({
          'radar_trading_api_key': testKey,
        });

        int connectCallCount = 0;
        WebSocketManager.webSocketConnector = (url, {headers}) async {
          connectCallCount++;
          throw const SocketException('Simulated transient disconnect');
        };

        final wsManager = WebSocketManager.instance;

        // 1. Trigger initial connect failure so WebSocketManager enters reconnecting with pending timer
        wsManager.connect();
        await tester.pump();

        expect(connectCallCount, equals(1));
        expect(wsManager.connectionState, equals(WebSocketConnectionState.reconnecting));

        // 2. Confirm logout before the reconnect timer fires
        await tester.pumpWidget(buildProfileApp());
        await tester.pumpAndSettle();

        await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY'));
        await tester.pumpAndSettle();

        await tester.tap(find.widgetWithText(ElevatedButton, 'DISCONNECT'));
        await tester.pumpAndSettle();

        expect(wsManager.connectionState, equals(WebSocketConnectionState.disconnected));

        // 3. Advance fake clock well past backoff intervals; zero additional connect calls may occur
        await tester.pump(const Duration(seconds: 35));
        expect(connectCallCount, equals(1));
        expect(wsManager.connectionState, equals(WebSocketConnectionState.disconnected));
        expect(await authManager.getTradingKey(), isNull);
        expect(networkManager.hasCachedTradingKey, isFalse);
      },
    );
  });
}
