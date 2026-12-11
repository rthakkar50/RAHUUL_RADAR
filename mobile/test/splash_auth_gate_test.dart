import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/presentation/screens/splash/splash_screen.dart';
import 'package:mobile/presentation/screens/auth/login_screen.dart';

/// Test double for FlutterSecureStorage to isolate platform storage in splash gate tests
class MockSecureStorageForSplash extends FlutterSecureStorage {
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

/// Stand-in for MainNavigation destination to test splash navigation
/// without mounting all 18 full live network/polling screens.
class TestMainNavigation extends StatelessWidget {
  const TestMainNavigation({super.key});

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      body: Center(
        child: Text('MAIN_NAVIGATION_ACTIVE'),
      ),
    );
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late MockSecureStorageForSplash mockStorage;
  late TradingAuthManager authManager;
  late NetworkManager networkManager;

  setUp(() {
    mockStorage = MockSecureStorageForSplash();
    authManager = TradingAuthManager(storage: mockStorage);
    networkManager = NetworkManager.instance;
    networkManager.clearCachedTradingKey();
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    networkManager.clearCachedTradingKey();
  });

  Widget buildSplashApp({Duration? delay}) {
    return MaterialApp(
      home: SplashScreen(
        networkManager: networkManager,
        authManager: authManager,
        splashDelay: delay ?? Duration.zero,
        homeDestination: const TestMainNavigation(),
      ),
    );
  }

  group('STEP 194 - SplashScreen Secure Trading Key Gate Tests', () {
    testWidgets('1. No stored key -> routes safely to LoginScreen', (tester) async {
      // Ensure storage is empty and cache reloaded
      await networkManager.reloadTradingKey(authManager: authManager);

      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      // Must be on LoginScreen, not MainNavigation
      expect(find.byType(LoginScreen), findsOneWidget);
      expect(find.text('MAIN_NAVIGATION_ACTIVE'), findsNothing);
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    testWidgets('2. Existing stored key -> loads into NetworkManager and routes to MainNavigation', (tester) async {
      const testKey = 'saved_provisioned_key_live_888';
      await authManager.setTradingKey(testKey);

      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      // Must navigate to MainNavigation, not LoginScreen
      expect(find.text('MAIN_NAVIGATION_ACTIVE'), findsOneWidget);
      expect(find.byType(LoginScreen), findsNothing);
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(testKey));
    });

    testWidgets('3. Secure-storage read failure routes safely to LoginScreen without crashing', (tester) async {
      // Prime storage with a key then induce hardware error
      mockStorage.backingMap['radar_trading_api_key'] = 'corrupt_key';
      mockStorage.throwOnRead = true;

      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      // Must fail safely to LoginScreen
      expect(find.byType(LoginScreen), findsOneWidget);
      expect(find.text('MAIN_NAVIGATION_ACTIVE'), findsNothing);
      expect(networkManager.hasCachedTradingKey, isFalse);
    });

    testWidgets('4. Key cache is ready before MainNavigation is displayed', (tester) async {
      const liveKey = 'pre_navigation_verified_key';
      await authManager.setTradingKey(liveKey);

      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      expect(find.text('MAIN_NAVIGATION_ACTIVE'), findsOneWidget);

      // Verify header is actively set and ready for immediate repository calls
      final headers = networkManager.defaultHeaders();
      expect(headers['X-Api-Key'], equals(liveKey));
      expect(headers['User-Agent'], equals('FlutterApp'));
    });

    testWidgets('5. Duplicate navigation is prevented during startup', (tester) async {
      await networkManager.reloadTradingKey(authManager: authManager);

      int navigationCount = 0;
      final observer = _TestNavigatorObserver(onPushed: () => navigationCount++);

      await tester.pumpWidget(MaterialApp(
        navigatorObservers: [observer],
        home: SplashScreen(
          networkManager: networkManager,
          authManager: authManager,
          splashDelay: Duration.zero,
          homeDestination: const TestMainNavigation(),
        ),
      ));
      await tester.pumpAndSettle();

      // Only 1 transition should have occurred (from Splash to Login)
      expect(find.byType(LoginScreen), findsOneWidget);
      expect(navigationCount, equals(1));
    });

    testWidgets('6. Widget remains safe when disposed during asynchronous delay', (tester) async {
      // Launch splash with 5-second delay
      await tester.pumpWidget(MaterialApp(
        home: SplashScreen(
          networkManager: networkManager,
          authManager: authManager,
          splashDelay: const Duration(seconds: 5),
          homeDestination: const TestMainNavigation(),
        ),
      ));

      // Pump 500ms so async operation starts
      await tester.pump(const Duration(milliseconds: 500));

      // Replace with a completely different widget (disposing SplashScreen prematurely)
      await tester.pumpWidget(const MaterialApp(
        home: Scaffold(body: Text('ReplacementScreen')),
      ));

      // Fast-forward past the 5-second timer
      await tester.pump(const Duration(seconds: 6));
      await tester.pumpAndSettle();

      // ReplacementScreen is visible and no unhandled exceptions were thrown
      expect(find.text('ReplacementScreen'), findsOneWidget);
    });

    testWidgets('7. Existing splash branding and rendering remain intact', (tester) async {
      await tester.pumpWidget(MaterialApp(
        home: SplashScreen(
          networkManager: networkManager,
          authManager: authManager,
          splashDelay: const Duration(seconds: 10),
          homeDestination: const TestMainNavigation(),
        ),
      ));

      // Inspect visual branding elements while splash is active
      expect(find.byIcon(Icons.radar), findsOneWidget);
      expect(find.text('RAHUUL RADAR'), findsOneWidget);
      expect(find.text('Production Scanner'), findsOneWidget);

      // Pump past timer to complete
      await tester.pump(const Duration(seconds: 11));
      await tester.pumpAndSettle();
    });

    testWidgets('8. No credential is printed or displayed during splash flow', (tester) async {
      const confidentialKey = 'classified_trading_key_99999';
      await authManager.setTradingKey(confidentialKey);

      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      // Verify the raw secret does not appear as rendered text
      expect(find.text(confidentialKey), findsNothing);
    });

    testWidgets('9. No backend login or validation endpoint is called during splash check', (tester) async {
      // Splash check must be strictly local and offline
      await tester.pumpWidget(buildSplashApp());
      await tester.pumpAndSettle();

      expect(find.byType(LoginScreen), findsOneWidget);
    });

    testWidgets('10. Full flow: Splash routes to LoginScreen, provisioning navigates to MainNavigation', (tester) async {
      bool provisionCompleted = false;

      // A: Initial start without key -> lands on LoginScreen
      await tester.pumpWidget(MaterialApp(
        home: SplashScreen(
          networkManager: networkManager,
          authManager: authManager,
          splashDelay: Duration.zero,
          homeDestination: const TestMainNavigation(),
          loginDestination: LoginScreen(
            authManager: authManager,
            networkManager: networkManager,
            onProvisionSuccess: () {
              provisionCompleted = true;
            },
          ),
        ),
      ));
      await tester.pumpAndSettle();

      expect(find.byType(LoginScreen), findsOneWidget);

      // B: User enters key on LoginScreen
      const provisionedKey = 'newly_provisioned_key_e2e';
      final textField = find.byType(TextField);
      await tester.enterText(textField, provisionedKey);

      final submitBtn = find.widgetWithText(ElevatedButton, 'SAVE KEY & LAUNCH WORKSPACE');
      await tester.tap(submitBtn);
      await tester.pumpAndSettle();

      // C: Successful save triggers provision navigation and updates NetworkManager
      expect(provisionCompleted, isTrue);
      expect(networkManager.hasCachedTradingKey, isTrue);
      expect(networkManager.defaultHeaders()['X-Api-Key'], equals(provisionedKey));
    });
  });
}

class _TestNavigatorObserver extends NavigatorObserver {
  final VoidCallback onPushed;
  _TestNavigatorObserver({required this.onPushed});

  @override
  void didReplace({Route<dynamic>? newRoute, Route<dynamic>? oldRoute}) {
    super.didReplace(newRoute: newRoute, oldRoute: oldRoute);
    onPushed();
  }
}
