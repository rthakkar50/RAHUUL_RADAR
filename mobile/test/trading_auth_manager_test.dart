import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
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
  late TradingAuthManager authManager;

  setUp(() {
    mockStorage = MockFlutterSecureStorage();
    authManager = TradingAuthManager(storage: mockStorage);
    SharedPreferences.setMockInitialValues({});
  });

  group('TradingAuthManager - Secure Credential Lifecycle', () {
    test('1. Stores and retrieves provisioned trading key correctly', () async {
      const testKey = 'test_provisioned_trading_key_abc123';

      expect(await authManager.hasTradingKey(), isFalse);
      expect(await authManager.getTradingKey(), isNull);

      await authManager.setTradingKey(testKey);

      expect(await authManager.hasTradingKey(), isTrue);
      expect(await authManager.getTradingKey(), equals(testKey));
      expect(mockStorage.backingMap['radar_trading_api_key'], equals(testKey));
    });

    test('2. Clears trading key securely on request', () async {
      await authManager.setTradingKey('temporary_key_to_clear');
      expect(await authManager.hasTradingKey(), isTrue);

      await authManager.clearTradingKey();

      expect(await authManager.hasTradingKey(), isFalse);
      expect(await authManager.getTradingKey(), isNull);
      expect(mockStorage.backingMap.containsKey('radar_trading_api_key'), isFalse);
    });

    test('3. Returns null safely when no key is provisioned', () async {
      final key = await authManager.getTradingKey();
      final hasKey = await authManager.hasTradingKey();

      expect(key, isNull);
      expect(hasKey, isFalse);
    });

    test('4. Rejects empty and whitespace-only keys with ArgumentError', () async {
      expect(
        () => authManager.setTradingKey(''),
        throwsA(isA<ArgumentError>().having(
          (e) => e.message,
          'message',
          contains('empty or whitespace-only'),
        )),
      );

      expect(
        () => authManager.setTradingKey('    '),
        throwsA(isA<ArgumentError>()),
      );

      expect(
        () => authManager.setTradingKey('\t\r\n'),
        throwsA(isA<ArgumentError>()),
      );

      // Verify nothing was persisted
      expect(await authManager.getTradingKey(), isNull);
      expect(mockStorage.backingMap.isEmpty, isTrue);
    });

    test('5. Trims surrounding whitespace before storing', () async {
      const rawKeyWithWhitespace = '   isolated_clean_key_789 \n\t ';
      const expectedCleanKey = 'isolated_clean_key_789';

      await authManager.setTradingKey(rawKeyWithWhitespace);

      final retrieved = await authManager.getTradingKey();
      expect(retrieved, equals(expectedCleanKey));
      expect(mockStorage.backingMap['radar_trading_api_key'], equals(expectedCleanKey));
    });

    test('6. Handles secure storage read exceptions safely without leaking data', () async {
      mockStorage.backingMap['radar_trading_api_key'] = 'sensitive_key_val';
      mockStorage.throwOnRead = true;

      // Must degrade safely to null / false without unhandled exceptions
      final key = await authManager.getTradingKey();
      final hasKey = await authManager.hasTradingKey();

      expect(key, isNull);
      expect(hasKey, isFalse);
    });

    test('7. Propagates storage write and delete exceptions safely', () async {
      mockStorage.throwOnWrite = true;
      expect(
        () => authManager.setTradingKey('key_write_fail'),
        throwsA(isA<Exception>()),
      );

      mockStorage.throwOnWrite = false;
      mockStorage.throwOnDelete = true;
      expect(
        () => authManager.clearTradingKey(),
        throwsA(isA<Exception>()),
      );
    });

    test('8. Confirms that SharedPreferences is NOT used for credential storage', () async {
      final prefs = await SharedPreferences.getInstance();

      // Seed SharedPreferences with an unrelated key
      await prefs.setString('unrelated_setting', 'some_value');

      // Persist trading key through TradingAuthManager
      await authManager.setTradingKey('isolated_secure_key_111');

      // Verify SharedPreferences does NOT contain the trading key
      expect(prefs.containsKey('radar_trading_api_key'), isFalse);
      expect(prefs.getString('radar_trading_api_key'), isNull);
      expect(prefs.getKeys(), isNot(contains('radar_trading_api_key')));
      expect(prefs.getKeys(), equals({'unrelated_setting'}));

      // Verify FlutterSecureStorage DOES contain the trading key
      expect(mockStorage.backingMap['radar_trading_api_key'], equals('isolated_secure_key_111'));
    });

    test('9. Stored key presence is purely local and makes no server validation claim', () async {
      // Provisioning a key locally only establishes local possession, not validity
      await authManager.setTradingKey('arbitrary_local_token_xyz');
      expect(await authManager.hasTradingKey(), isTrue);

      // Even an arbitrary format is stored; server validation occurs only upon live API calls
      final key = await authManager.getTradingKey();
      expect(key, equals('arbitrary_local_token_xyz'));
    });

    test('10. Singleton instance exists and initializes without runtime errors', () {
      final instance1 = TradingAuthManager.instance;
      final instance2 = TradingAuthManager.instance;

      expect(identical(instance1, instance2), isTrue);
    });
  });
}
