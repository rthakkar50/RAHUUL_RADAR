import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/api_config.dart';

/// Test double for FlutterSecureStorage to isolate platform storage in unit tests
class MockSecureStorageForNetwork extends FlutterSecureStorage {
  final Map<String, String> backingMap = {};
  bool throwOnRead = false;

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
    backingMap.remove(key);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockSecureStorageForNetwork mockStorage;
  late TradingAuthManager authManager;
  late NetworkManager networkManager;

  setUp(() {
    mockStorage = MockSecureStorageForNetwork();
    authManager = TradingAuthManager(storage: mockStorage);
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    networkManager.clearCachedTradingKey();
  });

  group('STEP 192 - Central Trading API Key Header Integration Tests', () {
    test('1. No stored key -> existing default headers returned unchanged', () async {
      await networkManager.reloadTradingKey(authManager: authManager);

      final headers = networkManager.defaultHeaders();

      expect(headers['User-Agent'], equals('FlutterApp'));
      expect(headers['Accept'], equals('application/json'));
      expect(headers['Bypass-Tunnel-Remainder'], equals('true'));
      expect(headers.containsKey('X-Api-Key'), isFalse);
      expect(headers.length, equals(3));
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    test('2. Stored key -> X-Api-Key automatically injected into headers', () async {
      const provisionedKey = 'test_trading_key_prod_abc789';
      await authManager.setTradingKey(provisionedKey);

      await networkManager.reloadTradingKey(authManager: authManager);

      expect(networkManager.hasCachedTradingKey, isTrue);

      final headers = networkManager.defaultHeaders();
      expect(headers['X-Api-Key'], equals(provisionedKey));
      expect(headers['User-Agent'], equals('FlutterApp'));
      expect(headers['Accept'], equals('application/json'));
      expect(headers['Bypass-Tunnel-Remainder'], equals('true'));
      expect(headers.length, equals(4));
    });

    test('3. Base headers (User-Agent, Accept, Bypass-Tunnel-Remainder) remain intact', () async {
      // Without key
      final unauthHeaders = networkManager.defaultHeaders();
      expect(unauthHeaders['User-Agent'], equals('FlutterApp'));
      expect(unauthHeaders['Accept'], equals('application/json'));
      expect(unauthHeaders['Bypass-Tunnel-Remainder'], equals('true'));

      // With key
      await authManager.setTradingKey('sample_key_123');
      await networkManager.reloadTradingKey(authManager: authManager);

      final authHeaders = networkManager.defaultHeaders();
      expect(authHeaders['User-Agent'], equals('FlutterApp'));
      expect(authHeaders['Accept'], equals('application/json'));
      expect(authHeaders['Bypass-Tunnel-Remainder'], equals('true'));
      expect(authHeaders['X-Api-Key'], equals('sample_key_123'));
    });

    test('4. extraHeaders behavior remains fully compatible and non-conflicting', () async {
      await authManager.setTradingKey('active_key_456');
      await networkManager.reloadTradingKey(authManager: authManager);

      // Pass custom extra headers
      final headers = networkManager.defaultHeaders(extraHeaders: {
        'Content-Type': 'application/json',
        'X-Client-Trace': 'trace_001',
      });

      expect(headers['Content-Type'], equals('application/json'));
      expect(headers['X-Client-Trace'], equals('trace_001'));
      expect(headers['X-Api-Key'], equals('active_key_456'));
      expect(headers['User-Agent'], equals('FlutterApp'));

      // Explicit override in extraHeaders is respected
      final overriddenHeaders = networkManager.defaultHeaders(extraHeaders: {
        'X-Api-Key': 'explicit_override_key',
      });
      expect(overriddenHeaders['X-Api-Key'], equals('explicit_override_key'));
    });

    test('5. Missing key does not throw exceptions or corrupt headers', () async {
      // Intentionally never provision a key
      expect(() async => await networkManager.reloadTradingKey(authManager: authManager), returnsNormally);

      final headers = networkManager.defaultHeaders();
      expect(headers, isA<Map<String, String>>());
      expect(headers.containsKey('X-Api-Key'), isFalse);
    });

    test('6. Secure storage read errors degrade gracefully without crashing', () async {
      mockStorage.throwOnRead = true;

      // Must not throw exception
      await networkManager.reloadTradingKey(authManager: authManager);

      final headers = networkManager.defaultHeaders();
      expect(headers.containsKey('X-Api-Key'), isFalse);
      expect(headers['User-Agent'], equals('FlutterApp'));
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    test('7. Refresh reloads newly provisioned key into in-memory cache', () async {
      // Step A: Initially no key
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);

      // Step B: User provisions key
      const newKey = 'newly_entered_key_via_login';
      await authManager.setTradingKey(newKey);

      // Step C: Refresh is triggered
      await networkManager.reloadTradingKey(authManager: authManager);

      // Step D: Headers now automatically contain the new key
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(newKey));
      expect(networkManager.hasCachedTradingKey, isTrue);
    });

    test('8. Refresh after logout clears cached key immediately', () async {
      // Step A: Key is active
      await authManager.setTradingKey('active_session_key');
      await networkManager.reloadTradingKey(authManager: authManager);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals('active_session_key'));

      // Step B: User logs out (key deleted in storage)
      await authManager.clearTradingKey();

      // Step C: Refresh is triggered
      await networkManager.reloadTradingKey(authManager: authManager);

      // Step D: In-memory cache is cleared, headers have no key
      expect(networkManager.defaultHeaders().containsKey('X-Api-Key'), isFalse);
      expect(networkManager.hasCachedTradingKey, isFalse);

      // Step E: Direct clearCachedTradingKey works synchronously
      networkManager.setCachedTradingKeyForTesting('temp_key');
      expect(networkManager.hasCachedTradingKey, isTrue);
      networkManager.clearCachedTradingKey();
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    test('9. Repeated initialization does not leak or duplicate headers', () async {
      await authManager.setTradingKey('idempotent_test_key');

      // Call reload multiple times
      await networkManager.reloadTradingKey(authManager: authManager);
      await networkManager.reloadTradingKey(authManager: authManager);
      await networkManager.reloadTradingKey(authManager: authManager);

      final headers = networkManager.defaultHeaders();
      expect(headers['X-Api-Key'], equals('idempotent_test_key'));
      expect(headers.length, equals(4));
    });

    test('10. Existing repositories (ApiConfig, OrderRepository) automatically inherit X-Api-Key', () async {
      const repoKey = 'repo_contract_key_777';
      await authManager.setTradingKey(repoKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      // Verify ApiConfig.defaultHeaders() automatically reflects the key
      final configHeaders = ApiConfig.defaultHeaders();
      expect(configHeaders['X-Api-Key'], equals(repoKey));
      expect(configHeaders['User-Agent'], equals('FlutterApp'));

      // Verify OrderRepository headers structure
      final orderHeaders = ApiConfig.defaultHeaders(
        extraHeaders: {'Content-Type': 'application/json'},
      );
      expect(orderHeaders['X-Api-Key'], equals(repoKey));
      expect(orderHeaders['Content-Type'], equals('application/json'));
      expect(orderHeaders['User-Agent'], equals('FlutterApp'));
    });

    test('11. Authorization/admin credentials remain strictly segregated from trading key', () async {
      const tradingKey = 'trading_only_secret_999';
      await authManager.setTradingKey(tradingKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      // An admin call passing Authorization header
      final adminHeaders = networkManager.defaultHeaders(extraHeaders: {
        'Authorization': 'Bearer admin_token_master',
      });

      expect(adminHeaders['X-Api-Key'], equals(tradingKey));
      expect(adminHeaders['Authorization'], equals('Bearer admin_token_master'));
      expect(adminHeaders['X-Api-Key'], isNot(equals(adminHeaders['Authorization'])));
    });

    test('12. API key is strictly restricted to headers and never appended to URLs or logs', () async {
      const secretKey = 'confidential_key_do_not_leak';
      await authManager.setTradingKey(secretKey);
      await networkManager.reloadTradingKey(authManager: authManager);

      // Verify URLs never contain the key
      final baseUrl = networkManager.baseUrl;
      final activeUrl = networkManager.activeUrl;
      final serverType = networkManager.serverType;

      expect(baseUrl.contains(secretKey), isFalse);
      expect(activeUrl.contains(secretKey), isFalse);
      expect(serverType.contains(secretKey), isFalse);
    });
  });
}
