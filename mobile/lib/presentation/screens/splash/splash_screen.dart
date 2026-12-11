import 'package:flutter/material.dart';
import '../../../core/auth/trading_auth_manager.dart';
import '../../../core/network/network_manager.dart';
import '../../navigation/main_navigation.dart';
import '../auth/login_screen.dart';

class SplashScreen extends StatefulWidget {
  final NetworkManager? networkManager;
  final TradingAuthManager? authManager;
  final Duration? splashDelay;
  final Widget? homeDestination;
  final Widget? loginDestination;

  const SplashScreen({
    super.key,
    this.networkManager,
    this.authManager,
    this.splashDelay,
    this.homeDestination,
    this.loginDestination,
  });

  @override
  State<SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends State<SplashScreen> {
  bool _hasNavigated = false;

  @override
  void initState() {
    super.initState();
    _initializeAndNavigate();
  }

  Future<void> _initializeAndNavigate() async {
    final delay = widget.splashDelay ?? const Duration(seconds: 2);
    if (delay > Duration.zero) {
      await Future.delayed(delay);
    }

    if (!mounted || _hasNavigated) return;

    final netManager = widget.networkManager ?? NetworkManager.instance;
    bool hasValidTradingKey = false;

    try {
      await netManager.reloadTradingKey(authManager: widget.authManager);
      hasValidTradingKey = netManager.hasCachedTradingKey;
    } catch (_) {
      hasValidTradingKey = false;
    }

    if (!mounted || _hasNavigated) return;
    _hasNavigated = true;

    if (hasValidTradingKey) {
      Navigator.pushReplacement(
        context,
        MaterialPageRoute(
          builder: (context) => widget.homeDestination ?? const MainNavigation(),
        ),
      );
    } else {
      Navigator.pushReplacement(
        context,
        MaterialPageRoute(
          builder: (context) => widget.loginDestination ?? LoginScreen(
            authManager: widget.authManager,
            networkManager: widget.networkManager,
          ),
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      body: Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(Icons.radar, size: 80, color: Colors.blueAccent),
            SizedBox(height: 16),
            Text(
              'RAHUUL RADAR',
              style: TextStyle(
                fontSize: 24,
                fontWeight: FontWeight.bold,
                letterSpacing: 2,
              ),
            ),
            SizedBox(height: 8),
            Text('Production Scanner', style: TextStyle(color: Colors.grey)),
          ],
        ),
      ),
    );
  }
}
