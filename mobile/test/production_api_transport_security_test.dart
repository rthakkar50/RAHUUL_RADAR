import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/api_config.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late NetworkManager networkManager;

  setUp(() {
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    networkManager.setEnvForTesting('Production');
    networkManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    networkManager.clearCachedTradingKey();
    networkManager.setEnvForTesting('Production');
    networkManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
  });

  group('STEP 197 - Production API Transport Security & HTTPS Hardening', () {
    test('1. Production Default URL and Base URL are verified HTTPS', () {
      expect(NetworkManager.defaultProductionUrl, equals('https://rahuulradar.duckdns.org'));
      expect(NetworkManager.defaultRenderUrl, equals('https://rahuulradar.duckdns.org'));
      expect(networkManager.baseUrl, equals('https://rahuulradar.duckdns.org/api/v1'));
      expect(ApiConfig.baseUrl, equals('https://rahuulradar.duckdns.org/api/v1'));
    });

    test('2. Verified HTTPS Production Target attaches trading credentials', () {
      const testKey = 'test_trading_key_secure_prod_999';
      networkManager.setCachedTradingKeyForTesting(testKey);

      // Default production headers with no target specified
      final defaultHeaders = networkManager.defaultHeaders();
      expect(defaultHeaders['X-Api-Key'], equals(testKey));
      expect(defaultHeaders['User-Agent'], equals('FlutterApp'));
      expect(defaultHeaders['Accept'], equals('application/json'));

      // Explicit verified HTTPS target
      final explicitHttpsHeaders = networkManager.defaultHeaders(
        targetUrl: 'https://api.rahuulradar.com/api/v1/orders',
      );
      expect(explicitHttpsHeaders['X-Api-Key'], equals(testKey));
    });

    test('3. Public HTTP IP (80.225.242.87) NEVER receives trading credentials', () {
      const testKey = 'test_trading_key_secret_123';
      networkManager.setCachedTradingKeyForTesting(testKey);

      // Target verification check
      expect(NetworkManager.isSecureTransportTarget('http://80.225.242.87:8000'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('http://80.225.242.87:8000/api/v1/orders'), isFalse);

      // Cached key must not be attached to public HTTP IP
      final headers = networkManager.defaultHeaders(
        targetUrl: 'http://80.225.242.87:8000/api/v1/orders',
      );
      expect(headers.containsKey('X-Api-Key'), isFalse);

      // Caller-injected key in extraHeaders must be stripped
      final strippedHeaders = networkManager.defaultHeaders(
        extraHeaders: {'X-Api-Key': 'explicit_insecure_leak'},
        targetUrl: 'http://80.225.242.87:8000',
      );
      expect(strippedHeaders.containsKey('X-Api-Key'), isFalse);
    });

    test('4. External unencrypted HTTP domains NEVER receive trading credentials', () {
      const testKey = 'test_trading_key_secret_123';
      networkManager.setCachedTradingKeyForTesting(testKey);

      expect(NetworkManager.isSecureTransportTarget('http://api.rahuulradar.com'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('http://example.com/api'), isFalse);

      final headers = networkManager.defaultHeaders(
        targetUrl: 'http://api.rahuulradar.com/api/v1/orders',
      );
      expect(headers.containsKey('X-Api-Key'), isFalse);
    });

    test('5. Approved loopback development hosts permit HTTP in non-release mode', () {
      const testKey = 'test_dev_trading_key_555';
      networkManager.setCachedTradingKeyForTesting(testKey);

      expect(NetworkManager.isSecureTransportTarget('http://127.0.0.1:8000'), isTrue);
      expect(NetworkManager.isSecureTransportTarget('http://localhost:8000'), isTrue);
      expect(NetworkManager.isSecureTransportTarget('http://10.0.2.2:8000'), isTrue);

      final loopbackHeaders = networkManager.defaultHeaders(
        targetUrl: 'http://127.0.0.1:8000/api/v1/orders',
      );
      expect(loopbackHeaders['X-Api-Key'], equals(testKey));

      final emulatorHeaders = networkManager.defaultHeaders(
        targetUrl: 'http://10.0.2.2:8000/api/v1/orders',
      );
      expect(emulatorHeaders['X-Api-Key'], equals(testKey));
    });

    test('6. Local LAN HTTP IPs (192.168.x.x, 10.0.x.x non-emulator) NEVER receive credentials', () {
      const testKey = 'test_trading_key_secret_123';
      networkManager.setCachedTradingKeyForTesting(testKey);

      expect(NetworkManager.isSecureTransportTarget('http://192.168.29.57:8000'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('http://192.168.1.100:8000'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('http://10.0.0.5:8000'), isFalse);

      final lanHeaders = networkManager.defaultHeaders(
        targetUrl: 'http://192.168.29.57:8000/api/v1/orders',
      );
      expect(lanHeaders.containsKey('X-Api-Key'), isFalse);
    });

    test('7. Redirect Guard: HTTPS to HTTP downgrade is rejected', () {
      final originalHttps = Uri.parse('https://api.rahuulradar.com/api/v1/orders');
      final downgradedHttp = Uri.parse('http://api.rahuulradar.com/api/v1/orders');
      final downgradedIp = Uri.parse('http://80.225.242.87:8000/api/v1/orders');

      expect(NetworkManager.isSafeRedirect(originalUri: originalHttps, redirectUri: downgradedHttp), isFalse);
      expect(NetworkManager.isSafeRedirect(originalUri: originalHttps, redirectUri: downgradedIp), isFalse);
    });

    test('8. Redirect Guard: Cross-origin redirect strips X-Api-Key', () {
      final original = Uri.parse('https://api.rahuulradar.com/api/v1/orders');
      final crossOrigin = Uri.parse('https://external-broker-gateway.com/api/v1/orders');

      final headers = {
        'User-Agent': 'FlutterApp',
        'Accept': 'application/json',
        'X-Api-Key': 'confidential_key_to_protect',
      };

      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: headers,
        originalUri: original,
        redirectUri: crossOrigin,
      );

      expect(sanitized.containsKey('X-Api-Key'), isFalse);
      expect(sanitized['User-Agent'], equals('FlutterApp'));
      expect(sanitized['Accept'], equals('application/json'));
    });

    test('9. Redirect Guard: Same-origin HTTPS redirect preserves X-Api-Key', () {
      final original = Uri.parse('https://api.rahuulradar.com/api/v1/orders');
      final sameOriginRedirect = Uri.parse('https://api.rahuulradar.com/api/v1/orders/302-target');

      final headers = {
        'User-Agent': 'FlutterApp',
        'Accept': 'application/json',
        'X-Api-Key': 'confidential_key_to_protect',
      };

      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: headers,
        originalUri: original,
        redirectUri: sameOriginRedirect,
      );

      expect(sanitized['X-Api-Key'], equals('confidential_key_to_protect'));
      expect(sanitized['User-Agent'], equals('FlutterApp'));
    });

    test('10. Header credential stripping is case-insensitive on insecure targets', () {
      final lowerCaseHeaders = networkManager.defaultHeaders(
        extraHeaders: {'x-api-key': 'leak_attempt_lower'},
        targetUrl: 'http://80.225.242.87:8000',
      );
      expect(lowerCaseHeaders.keys.any((k) => k.toLowerCase() == 'x-api-key'), isFalse);

      final upperCaseHeaders = networkManager.defaultHeaders(
        extraHeaders: {'X-API-KEY': 'leak_attempt_upper'},
        targetUrl: 'http://192.168.29.57:8000',
      );
      expect(upperCaseHeaders.keys.any((k) => k.toLowerCase() == 'x-api-key'), isFalse);
    });

    test('11. Malformed and invalid URLs handle security check safely without exceptions', () {
      expect(NetworkManager.isSecureTransportTarget(''), isFalse);
      expect(NetworkManager.isSecureTransportTarget('   '), isFalse);
      expect(NetworkManager.isSecureTransportTarget('not_a_valid_url'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('ftp://api.rahuulradar.com'), isFalse);
      expect(NetworkManager.isSecureTransportTarget('javascript:alert(1)'), isFalse);
    });

    test('12. In non-production mode with custom insecure activeUrl, credentials are blocked', () {
      networkManager.setEnvForTesting('Development');
      networkManager.setActiveUrlForTesting('http://80.225.242.87:8000');
      networkManager.setCachedTradingKeyForTesting('custom_env_key');

      expect(networkManager.baseUrl, equals('http://80.225.242.87:8000/api/v1'));

      // defaultHeaders without explicit targetUrl must inspect _activeUrl and block key
      final headers = networkManager.defaultHeaders();
      expect(headers.containsKey('X-Api-Key'), isFalse);
    });
  });
}
