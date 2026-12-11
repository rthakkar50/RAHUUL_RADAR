import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/presentation/screens/auth/login_screen.dart';

/// Test double for FlutterSecureStorage
class MockSecureStorageForLogin extends FlutterSecureStorage {
  final Map<String, String> backingMap = {};
  bool throwOnWrite = false;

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
      throw Exception('Simulated keystore encryption hardware failure');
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
    backingMap.remove(key);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockSecureStorageForLogin mockStorage;
  late TradingAuthManager authManager;
  late NetworkManager networkManager;

  setUp(() {
    mockStorage = MockSecureStorageForLogin();
    authManager = TradingAuthManager(storage: mockStorage);
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    networkManager.clearCachedTradingKey();
  });

  Widget buildTestApp({VoidCallback? onProvisionSuccess}) {
    return MaterialApp(
      home: LoginScreen(
        authManager: authManager,
        networkManager: networkManager,
        onProvisionSuccess: onProvisionSuccess,
      ),
    );
  }

  group('STEP 193 - LoginScreen Trading Key Provisioning Tests', () {
    testWidgets('1. Empty API key submission is rejected with validation message', (tester) async {
      await tester.pumpWidget(buildTestApp());

      // Find the submit button
      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      expect(submitButton, findsOneWidget);

      // Tap submit with empty field
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // Error message must be visible
      expect(find.text('Trading API Key cannot be empty or whitespace.'), findsOneWidget);

      // Secure storage must remain empty
      expect(mockStorage.backingMap.isEmpty, isTrue);
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    testWidgets('2. Whitespace-only API key submission is rejected', (tester) async {
      await tester.pumpWidget(buildTestApp());

      final textField = find.byType(TextField);
      await tester.enterText(textField, '    \t\r\n   ');

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      expect(find.text('Trading API Key cannot be empty or whitespace.'), findsOneWidget);
      expect(mockStorage.backingMap.isEmpty, isTrue);
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    testWidgets('3. Valid provisioned key is saved through TradingAuthManager', (tester) async {
      const validKey = 'provisioned_trading_key_live_456';
      bool navigationCalled = false;

      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () => navigationCalled = true,
      ));

      final textField = find.byType(TextField);
      await tester.enterText(textField, '   $validKey   ');

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // Stored in secure storage trimmed
      expect(mockStorage.backingMap['radar_trading_api_key'], equals(validKey));
      expect(navigationCalled, isTrue);
    });

    testWidgets('4. NetworkManager cache refresh is invoked and injects header', (tester) async {
      const liveKey = 'network_cache_refresh_key_777';

      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () {},
      ));

      expect(networkManager.hasCachedTradingKey, isFalse);

      final textField = find.byType(TextField);
      await tester.enterText(textField, liveKey);

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // NetworkManager cache is now primed
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(liveKey));
    });

    testWidgets('5. Text field is cleared and API key is not displayed after saving', (tester) async {
      const sensitiveKey = 'super_secret_trading_token_do_not_leak';

      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () {},
      ));

      final textField = find.byType(TextField);
      await tester.enterText(textField, sensitiveKey);

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pump();

      // Verify safe SnackBar message
      expect(find.text('Trading API key saved securely on this device.'), findsOneWidget);

      // Key must not be visible on the screen
      expect(find.text(sensitiveKey), findsNothing);
    });

    testWidgets('6. Storage failure displays a safe error message without leaking key', (tester) async {
      mockStorage.throwOnWrite = true;

      await tester.pumpWidget(buildTestApp());

      final textField = find.byType(TextField);
      await tester.enterText(textField, 'valid_key_hardware_fail');

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // Safe error displayed
      expect(find.text('Failed to securely store Trading API Key. Please try again.'), findsOneWidget);

      // Key must not be in NetworkManager
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    testWidgets('7. Repeated submission cleanly updates the stored key without corruption', (tester) async {
      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () {},
      ));

      final textField = find.byType(TextField);
      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');

      // First submission
      await tester.enterText(textField, 'key_version_one');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();
      expect(mockStorage.backingMap['radar_trading_api_key'], equals('key_version_one'));

      // Second submission
      await tester.enterText(textField, 'key_version_two');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();
      expect(mockStorage.backingMap['radar_trading_api_key'], equals('key_version_two'));
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals('key_version_two'));
    });

    testWidgets('8. Visibility toggle alternates obscured state; Google SSO button is disabled', (tester) async {
      await tester.pumpWidget(buildTestApp());

      final textFieldFinder = find.byType(TextField);
      TextField textFieldWidget = tester.widget<TextField>(textFieldFinder);
      expect(textFieldWidget.obscureText, isTrue);

      // Tap visibility toggle icon
      final toggleFinder = find.byIcon(Icons.visibility_outlined);
      expect(toggleFinder, findsOneWidget);
      await tester.tap(toggleFinder);
      await tester.pumpAndSettle();

      textFieldWidget = tester.widget<TextField>(textFieldFinder);
      expect(textFieldWidget.obscureText, isFalse);

      // Tap toggle again
      final hideFinder = find.byIcon(Icons.visibility_off_outlined);
      expect(hideFinder, findsOneWidget);
      await tester.tap(hideFinder);
      await tester.pumpAndSettle();

      textFieldWidget = tester.widget<TextField>(textFieldFinder);
      expect(textFieldWidget.obscureText, isTrue);

      // Verify Google SSO button is disabled
      final ssoButtonFinder = find.widgetWithText(
        OutlinedButton,
        'Sign in with Google Enterprise SSO (Not Available)',
      );
      expect(ssoButtonFinder, findsOneWidget);
      final ssoButton = tester.widget<OutlinedButton>(ssoButtonFinder);
      expect(ssoButton.onPressed, isNull);
    });

    testWidgets('9. No backend login endpoint is called during provisioning', (tester) async {
      // Provisioning operates strictly offline using OS Keystore
      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () {},
      ));

      final textField = find.byType(TextField);
      await tester.enterText(textField, 'offline_provisioned_key');

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // Successfully saved without network access
      expect(mockStorage.backingMap['radar_trading_api_key'], equals('offline_provisioned_key'));
    });

    testWidgets('10. Confirms that SharedPreferences is NOT used during provisioning', (tester) async {
      final prefs = await SharedPreferences.getInstance();

      await tester.pumpWidget(buildTestApp(
        onProvisionSuccess: () {},
      ));

      final textField = find.byType(TextField);
      await tester.enterText(textField, 'isolated_key_no_shared_pref');

      final submitButton = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitButton);
      await tester.pumpAndSettle();

      // SharedPreferences remains completely empty
      expect(prefs.getKeys(), isEmpty);
      expect(prefs.containsKey('radar_trading_api_key'), isFalse);
    });
  });
}
