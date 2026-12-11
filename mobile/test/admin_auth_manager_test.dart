import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/auth/admin_auth_manager.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';

/// In-memory test double for FlutterSecureStorage to verify platform storage interactions
class MockFlutterSecureStorage extends FlutterSecureStorage {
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
      throw Exception('Simulated secure storage hardware read failure');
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
      throw Exception('Simulated secure storage hardware write failure');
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
      throw Exception('Simulated secure storage hardware delete failure');
    }
    backingMap.remove(key);
  }

  @override
  Future<bool> containsKey({
    required String key,
    IOSOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    MacOsOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    if (throwOnRead) {
      throw Exception('Simulated secure storage hardware read failure');
    }
    return backingMap.containsKey(key);
  }

  @override
  Future<void> deleteAll({
    IOSOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    MacOsOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    backingMap.clear();
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockFlutterSecureStorage mockStorage;
  late AdminAuthManager adminManager;
  late TradingAuthManager tradingManager;

  setUp(() {
    mockStorage = MockFlutterSecureStorage();
    adminManager = AdminAuthManager(storage: mockStorage);
    tradingManager = TradingAuthManager(storage: mockStorage);
    SharedPreferences.setMockInitialValues({});
  });

  group('AdminAuthManager - Secure Credential Lifecycle', () {
    test('1. Stores and retrieves provisioned admin token correctly', () async {
      const testToken = 'test_provisioned_admin_token_xyz987';

      expect(await adminManager.hasAdminToken(), isFalse);
      expect(await adminManager.getAdminToken(), isNull);

      await adminManager.setAdminToken(testToken);

      expect(await adminManager.hasAdminToken(), isTrue);
      expect(await adminManager.getAdminToken(), equals(testToken));
      expect(mockStorage.backingMap['radar_admin_auth_token'], equals(testToken));
    });

    test('2. Clears admin token securely on request', () async {
      await adminManager.setAdminToken('temporary_admin_token_to_clear');
      expect(await adminManager.hasAdminToken(), isTrue);

      await adminManager.clearAdminToken();

      expect(await adminManager.hasAdminToken(), isFalse);
      expect(await adminManager.getAdminToken(), isNull);
      expect(mockStorage.backingMap.containsKey('radar_admin_auth_token'), isFalse);
    });

    test('3. Returns null safely when no admin token is provisioned', () async {
      final token = await adminManager.getAdminToken();
      final hasToken = await adminManager.hasAdminToken();

      expect(token, isNull);
      expect(hasToken, isFalse);
    });

    test('4. Rejects empty and whitespace-only admin tokens with ArgumentError', () async {
      expect(
        () => adminManager.setAdminToken(''),
        throwsA(isA<ArgumentError>().having(
          (e) => e.message,
          'message',
          contains('empty or whitespace-only'),
        )),
      );

      expect(
        () => adminManager.setAdminToken('    '),
        throwsA(isA<ArgumentError>()),
      );

      expect(
        () => adminManager.setAdminToken('\t\r\n'),
        throwsA(isA<ArgumentError>()),
      );

      // Verify nothing was persisted
      expect(await adminManager.getAdminToken(), isNull);
      expect(mockStorage.backingMap.isEmpty, isTrue);
    });

    test('5. Trims surrounding whitespace before storing', () async {
      const rawTokenWithWhitespace = '   isolated_clean_admin_token_456 \n\t ';
      const expectedCleanToken = 'isolated_clean_admin_token_456';

      await adminManager.setAdminToken(rawTokenWithWhitespace);

      final retrieved = await adminManager.getAdminToken();
      expect(retrieved, equals(expectedCleanToken));
      expect(mockStorage.backingMap['radar_admin_auth_token'], equals(expectedCleanToken));
    });

    test('6. Handles secure storage read exceptions safely without leaking data', () async {
      mockStorage.backingMap['radar_admin_auth_token'] = 'sensitive_admin_val';
      mockStorage.throwOnRead = true;

      // Must degrade safely to null / false without unhandled exceptions
      final token = await adminManager.getAdminToken();
      final hasToken = await adminManager.hasAdminToken();

      expect(token, isNull);
      expect(hasToken, isFalse);
    });

    test('7. Propagates storage write and delete exceptions safely', () async {
      mockStorage.throwOnWrite = true;
      expect(
        () => adminManager.setAdminToken('token_write_fail'),
        throwsA(isA<Exception>()),
      );

      mockStorage.throwOnWrite = false;
      mockStorage.throwOnDelete = true;
      expect(
        () => adminManager.clearAdminToken(),
        throwsA(isA<Exception>()),
      );
    });

    test('8. Confirms that SharedPreferences is NOT used for admin token storage', () async {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('unrelated_setting', 'some_value');

      await adminManager.setAdminToken('isolated_secure_admin_token_777');

      expect(prefs.containsKey('radar_admin_auth_token'), isFalse);
      expect(prefs.getString('radar_admin_auth_token'), isNull);
      expect(prefs.getKeys(), isNot(contains('radar_admin_auth_token')));
      expect(prefs.getKeys(), equals({'unrelated_setting'}));

      expect(mockStorage.backingMap['radar_admin_auth_token'], equals('isolated_secure_admin_token_777'));
    });

    test('9. Isolation: Clearing Trading Key does NOT delete Admin Token', () async {
      const tradingKey = 'trading_operator_key_111';
      const adminToken = 'admin_master_token_999';

      await tradingManager.setTradingKey(tradingKey);
      await adminManager.setAdminToken(adminToken);

      expect(mockStorage.backingMap['radar_trading_api_key'], equals(tradingKey));
      expect(mockStorage.backingMap['radar_admin_auth_token'], equals(adminToken));

      // Clear Trading Key (e.g. user profile logout)
      await tradingManager.clearTradingKey();

      // Verify Trading Key is gone, but Admin Token is completely intact
      expect(await tradingManager.hasTradingKey(), isFalse);
      expect(await tradingManager.getTradingKey(), isNull);
      expect(await adminManager.hasAdminToken(), isTrue);
      expect(await adminManager.getAdminToken(), equals(adminToken));
      expect(mockStorage.backingMap.containsKey('radar_trading_api_key'), isFalse);
      expect(mockStorage.backingMap['radar_admin_auth_token'], equals(adminToken));
    });

    test('10. Isolation: Clearing Admin Token does NOT delete Trading Key', () async {
      const tradingKey = 'trading_operator_key_222';
      const adminToken = 'admin_master_token_888';

      await tradingManager.setTradingKey(tradingKey);
      await adminManager.setAdminToken(adminToken);

      // Clear Admin Token
      await adminManager.clearAdminToken();

      // Verify Admin Token is gone, but Trading Key is completely intact
      expect(await adminManager.hasAdminToken(), isFalse);
      expect(await adminManager.getAdminToken(), isNull);
      expect(await tradingManager.hasTradingKey(), isTrue);
      expect(await tradingManager.getTradingKey(), equals(tradingKey));
      expect(mockStorage.backingMap.containsKey('radar_admin_auth_token'), isFalse);
      expect(mockStorage.backingMap['radar_trading_api_key'], equals(tradingKey));
    });

    test('11. Singleton instance exists and initializes without runtime errors', () {
      final instance1 = AdminAuthManager.instance;
      final instance2 = AdminAuthManager.instance;

      expect(identical(instance1, instance2), isTrue);
    });
  });
}
