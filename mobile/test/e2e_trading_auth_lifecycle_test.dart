import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:http/http.dart' as http;
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/presentation/screens/splash/splash_screen.dart';
import 'package:mobile/presentation/screens/profile/user_profile_screen.dart';

/// Test double for FlutterSecureStorage to isolate platform storage in E2E lifecycle tests
class MockSecureStorageForE2E extends FlutterSecureStorage {
  final Map<String, String> backingMap = {};
  bool throwOnRead = false;
  bool throwOnWrite = false;
  bool throwOnDelete = false;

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
      throw Exception('Hardware keystore unavailable');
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
      throw Exception('Hardware keystore write failed');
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
    if (throwOnDelete) {
      throw Exception('Hardware keystore delete failed');
    }
    backingMap.remove(key);
  }
}

/// Capturing http.Client to inspect outgoing request headers and simulate server responses
class HeaderCapturingHttpClient extends http.BaseClient {
  http.BaseRequest? lastRequest;
  Map<String, String> lastHeaders = {};
  int mockStatusCode = 200;
  String mockResponseBody = jsonEncode({
    'order_id': 'ORD_E2E_9999',
    'status': 'SUBMITTED',
    'success': true,
  });

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    lastRequest = request;
    lastHeaders = Map<String, String>.from(request.headers);

    final bytes = utf8.encode(mockResponseBody);
    return http.StreamedResponse(
      Stream.value(bytes),
      mockStatusCode,
      contentLength: bytes.length,
      headers: {'content-type': 'application/json'},
    );
  }
}

class TestDestinationWidget extends StatelessWidget {
  const TestDestinationWidget({super.key});

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      body: Center(child: Text('TEST_MAIN_WORKSPACE_READY')),
    );
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockSecureStorageForE2E mockStorage;
  late TradingAuthManager authManager;
  late NetworkManager networkManager;
  late HeaderCapturingHttpClient capturingClient;
  late OrderRepository orderRepository;

  setUp(() {
    mockStorage = MockSecureStorageForE2E();
    authManager = TradingAuthManager(storage: mockStorage);
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    capturingClient = HeaderCapturingHttpClient();
    orderRepository = OrderRepository(client: capturingClient);
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    networkManager.clearCachedTradingKey();
  });

  group('STEP 196 - Flutter to FastAPI Trading Auth E2E Lifecycle Tests', () {
    testWidgets('1. Full Lifecycle: Provision -> Splash Reload -> Header Injection -> Order Execution', (tester) async {
      const syntheticTradingKey = 'synthetic_live_radar_api_key_step196';

      // Step A: TradingAuthManager stores the synthetic trading key
      await authManager.setTradingKey(syntheticTradingKey);
      expect(await authManager.getTradingKey(), equals(syntheticTradingKey));
      expect(networkManager.hasCachedTradingKey, isFalse);

      // Step B: SplashScreen boots and reloads trading key into NetworkManager cache
      await tester.pumpWidget(MaterialApp(
        home: SplashScreen(
          networkManager: networkManager,
          authManager: authManager,
          splashDelay: Duration.zero,
          homeDestination: const TestDestinationWidget(),
        ),
      ));
      await tester.pumpAndSettle();

      // Step C: Destination workspace is displayed and cache is available
      expect(find.text('TEST_MAIN_WORKSPACE_READY'), findsOneWidget);
      expect(networkManager.hasCachedTradingKey, isTrue);

      // Step D: NetworkManager.defaultHeaders() automatically injects X-Api-Key
      final headers = networkManager.defaultHeaders();
      expect(headers['X-Api-Key'], equals(syntheticTradingKey));
      expect(headers['User-Agent'], equals('FlutterApp'));

      // Step E: Existing OrderRepository executeOrder inherits X-Api-Key header
      capturingClient.mockStatusCode = 200;
      capturingClient.mockResponseBody = jsonEncode({
        'order_id': 'ORD_E2E_001',
        'status': 'SUBMITTED',
        'message': 'Order successfully placed',
      });

      final execResult = await orderRepository.executeOrder(
        symbol: 'RELIANCE',
        action: 'BUY',
        quantity: 10,
        orderType: 'MARKET',
      );

      expect(execResult.orderId, equals('ORD_E2E_001'));
      expect(execResult.status, equals('SUBMITTED'));
      expect(capturingClient.lastHeaders['X-Api-Key'], equals(syntheticTradingKey));
      expect(capturingClient.lastHeaders['User-Agent'], equals('FlutterApp'));
      expect(capturingClient.lastHeaders['Content-Type'], equals('application/json'));

      // Step F: Existing OrderRepository cancelOrder also inherits X-Api-Key header
      capturingClient.mockResponseBody = jsonEncode({
        'success': true,
        'order_id': 'ORD_E2E_001',
        'timestamp': 1791800000.0,
      });

      final cancelSuccess = await orderRepository.cancelOrder('ORD_E2E_001');
      expect(cancelSuccess, isTrue);
      expect(capturingClient.lastHeaders['X-Api-Key'], equals(syntheticTradingKey));
    });

    testWidgets('2. Post-Logout Lifecycle: Logout -> Storage & Cache Wiped -> No Key in Subsequent Requests', (tester) async {
      const activeKey = 'key_to_be_revoked_on_device_555';
      await authManager.setTradingKey(activeKey);
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isTrue);

      // Render UserProfileScreen and execute confirmed logout
      await tester.pumpWidget(MaterialApp(
        home: UserProfileScreen(
          authManager: authManager,
          networkManager: networkManager,
          loginDestination: const Scaffold(body: Text('LOGIN_PROVISION_SCREEN')),
        ),
      ));
      await tester.pumpAndSettle();

      // Trigger logout
      final disconnectBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT TRADING KEY');
      await tester.tap(disconnectBtn);
      await tester.pumpAndSettle();

      final confirmBtn = find.widgetWithText(ElevatedButton, 'DISCONNECT');
      await tester.tap(confirmBtn);
      await tester.pumpAndSettle();

      // Navigation stack cleared and lands on login screen
      expect(find.text('LOGIN_PROVISION_SCREEN'), findsOneWidget);

      // Verify hardware storage is empty
      expect(await authManager.getTradingKey(), isNull);
      expect(await authManager.hasTradingKey(), isFalse);

      // Verify in-memory cache is empty
      expect(networkManager.hasCachedTradingKey, isFalse);
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);
      expect(networkManager.defaultHeaders()['X-Api-Key'], isNull);

      // Verify subsequent order repository requests do NOT carry X-Api-Key
      capturingClient.mockStatusCode = 200;
      capturingClient.mockResponseBody = jsonEncode({'success': true, 'order_id': 'ORD_POST_LOGOUT'});

      await orderRepository.cancelOrder('ORD_POST_LOGOUT');
      expect(capturingClient.lastHeaders.containsKey('X-Api-Key'), isFalse);
      expect(capturingClient.lastHeaders['User-Agent'], equals('FlutterApp'));
    });

    test('3. Simulated Restart Lifecycle: Restores key only when storage is populated', () async {
      const persistedKey = 'device_persisted_key_across_reboots_777';

      // Scenario A: Storage has key, app process restarts (in-memory cache initialized as empty)
      await authManager.setTradingKey(persistedKey);
      networkManager.clearCachedTradingKey();
      expect(networkManager.hasCachedTradingKey, isFalse);

      // App boot sequence reloads
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(persistedKey));

      // Scenario B: Storage is cleared (e.g. user logged out before restart)
      await authManager.clearTradingKey();
      networkManager.clearCachedTradingKey();
      expect(networkManager.hasCachedTradingKey, isFalse);

      // App boot sequence attempts reload from empty storage
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isFalse);
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);
    });

    test('4. Failure and Recovery: Secure storage read error leaves system safely unauthenticated', () async {
      mockStorage.backingMap['radar_trading_api_key'] = 'unreadable_key';
      mockStorage.throwOnRead = true;

      // Reload degrades gracefully without crashing
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isFalse);
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);

      // Recovery: storage read resumes working
      mockStorage.throwOnRead = false;
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals('unreadable_key'));
    });

    test('5. Backend 401 Unauthorized handling preserves client stability', () async {
      capturingClient.mockStatusCode = 401;
      capturingClient.mockResponseBody = jsonEncode({
        'detail': 'Unauthorized: Invalid trading API key.',
      });

      expect(
        () async => await orderRepository.executeOrder(
          symbol: 'TCS',
          action: 'SELL',
          quantity: 5,
          orderType: 'MARKET',
        ),
        throwsA(isA<Exception>().having(
          (e) => e.toString(),
          'detail message',
          contains('Unauthorized: Invalid trading API key.'),
        )),
      );
    });

    test('6. Backend 503 Service Unavailable handling (server key missing)', () async {
      capturingClient.mockStatusCode = 503;
      capturingClient.mockResponseBody = jsonEncode({
        'detail': 'Trading service unavailable: server trading API key not configured.',
      });

      expect(
        () async => await orderRepository.executeOrder(
          symbol: 'INFY',
          action: 'BUY',
          quantity: 20,
          orderType: 'LIMIT',
          price: 1800.0,
        ),
        throwsA(isA<Exception>().having(
          (e) => e.toString(),
          'detail message',
          contains('Trading service unavailable'),
        )),
      );
    });

    test('7. Header Idempotence: Repeated reloads maintain single X-Api-Key without duplication', () async {
      const stableKey = 'stable_immutable_key_111';
      await authManager.setTradingKey(stableKey);

      for (int i = 0; i < 5; i++) {
        await networkManager.reloadTradingKey(authManager: authManager);
      }

      final headers = networkManager.defaultHeaders();
      expect(headers['X-Api-Key'], equals(stableKey));
      // Base headers: User-Agent, Accept, Bypass-Tunnel-Remainder, X-Api-Key = exactly 4
      expect(headers.length, equals(4));
    });
  });
}
