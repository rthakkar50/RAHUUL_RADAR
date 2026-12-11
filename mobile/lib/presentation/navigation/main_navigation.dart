import 'package:flutter/material.dart';
import '../../core/auth/trading_auth_manager.dart';
import '../../core/network/api_config.dart';
import '../../core/network/websocket_manager.dart';
import '../../core/version/app_version_manager.dart';
import '../screens/dashboard/dashboard_screen.dart';
import '../screens/orders/order_book_screen.dart';
import '../screens/portfolio/portfolio_screen.dart';
import '../screens/scanner/scanner_screen.dart';
import '../screens/settings/settings_screen.dart';

class MainNavigation extends StatefulWidget {
  const MainNavigation({super.key});

  @override
  State<MainNavigation> createState() => _MainNavigationState();
}

class _MainNavigationState extends State<MainNavigation>
    with WidgetsBindingObserver {
  int _currentIndex = 0;
  bool _isResumingWebSocket = false;

  late final List<Widget> _screens = [
    DashboardScreen(onNavigate: _navigateTo), // 0: Home
    const ScannerScreen(), // 1: Scanner
    const OrderBookScreen(), // 2: Orders
    const PortfolioScreen(), // 3: Portfolio
    const SettingsScreen(), // 4: Settings
  ];

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    ApiConfig.logProductionEvent(
      'INFO',
      'App initialized and listening to lifecycle events.',
    );
    _checkForUpdates();
    _connectAuthenticatedWebSocket();
  }

  Future<void> _connectAuthenticatedWebSocket() async {
    final hasKey = await TradingAuthManager.instance.hasTradingKey();
    if (!mounted || !hasKey) return;
    final ws = WebSocketManager.instance;
    if (ws.connectionState == WebSocketConnectionState.connected ||
        ws.connectionState == WebSocketConnectionState.connecting) {
      return;
    }
    ws.connect();
  }

  Future<void> _reconnectAuthenticatedWebSocketOnResume() async {
    if (_isResumingWebSocket) return;
    final ws = WebSocketManager.instance;
    if (ws.connectionState != WebSocketConnectionState.reconnecting) return;

    _isResumingWebSocket = true;
    try {
      final hasKey = await TradingAuthManager.instance.hasTradingKey();
      if (!mounted || !hasKey) return;
      if (ws.connectionState != WebSocketConnectionState.reconnecting) return;
      ws.connect();
    } finally {
      _isResumingWebSocket = false;
    }
  }

  Future<void> _checkForUpdates() async {
    final versionModel = await AppVersionManager.instance.checkAppVersion();
    if (versionModel != null && mounted) {
      AppVersionManager.instance.promptUpdateIfAvailable(context, versionModel);
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    super.didChangeAppLifecycleState(state);
    if (state == AppLifecycleState.resumed) {
      ApiConfig.logProductionEvent(
        'INFO',
        'App resumed from background. Validating connectivity.',
      );
      _reconnectAuthenticatedWebSocketOnResume();
    } else if (state == AppLifecycleState.paused) {
      ApiConfig.logProductionEvent('INFO', 'App paused into background.');
    }
  }

  void _navigateTo(int index) {
    if (index < 0 || index >= _screens.length) return;
    setState(() {
      _currentIndex = index;
    });
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final unselectedColor = colors.onSurface.withValues(alpha: 0.55);

    return Scaffold(
      body: IndexedStack(index: _currentIndex, children: _screens),
      bottomNavigationBar: Container(
        decoration: BoxDecoration(
          border: Border(
            top: BorderSide(color: theme.dividerColor, width: 1),
          ),
        ),
        child: NavigationBarTheme(
          data: NavigationBarThemeData(
            labelTextStyle: WidgetStateProperty.resolveWith((states) {
              if (states.contains(WidgetState.selected)) {
                return TextStyle(
                  color: colors.primary,
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                );
              }
              return TextStyle(
                color: unselectedColor,
                fontSize: 12,
                fontWeight: FontWeight.w400,
              );
            }),
          ),
          child: NavigationBar(
            height: 64,
            selectedIndex: _currentIndex,
            onDestinationSelected: _navigateTo,
            backgroundColor: theme.scaffoldBackgroundColor,
            surfaceTintColor: Colors.transparent,
            indicatorColor: colors.primary.withValues(alpha: 0.14),
            destinations: [
              NavigationDestination(
                icon: Icon(Icons.home_outlined, color: unselectedColor, size: 22),
                selectedIcon: Icon(Icons.home, color: colors.primary, size: 22),
                label: 'Home',
              ),
              NavigationDestination(
                icon: Icon(Icons.radar_outlined, color: unselectedColor, size: 22),
                selectedIcon: Icon(Icons.radar, color: colors.primary, size: 22),
                label: 'Scanner',
              ),
              NavigationDestination(
                icon: Icon(Icons.receipt_long_outlined, color: unselectedColor, size: 22),
                selectedIcon: Icon(Icons.receipt_long, color: colors.primary, size: 22),
                label: 'Orders',
              ),
              NavigationDestination(
                icon: Icon(Icons.pie_chart_outline, color: unselectedColor, size: 22),
                selectedIcon: Icon(Icons.pie_chart, color: colors.primary, size: 22),
                label: 'Portfolio',
              ),
              NavigationDestination(
                icon: Icon(Icons.settings_outlined, color: unselectedColor, size: 22),
                selectedIcon: Icon(Icons.settings, color: colors.primary, size: 22),
                label: 'Settings',
              ),
            ],
          ),
        ),
      ),
    );
  }
}
