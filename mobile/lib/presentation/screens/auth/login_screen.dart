import 'package:flutter/material.dart';
import '../../../core/auth/trading_auth_manager.dart';
import '../../../core/network/network_manager.dart';
import '../../navigation/main_navigation.dart';

class LoginScreen extends StatefulWidget {
  final TradingAuthManager? authManager;
  final NetworkManager? networkManager;
  final VoidCallback? onProvisionSuccess;

  const LoginScreen({
    super.key,
    this.authManager,
    this.networkManager,
    this.onProvisionSuccess,
  });

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final TextEditingController _apiKeyController = TextEditingController();
  bool _obscureKey = true;
  bool _isSubmitting = false;
  String? _errorMessage;

  @override
  void dispose() {
    _apiKeyController.dispose();
    super.dispose();
  }

  Future<void> _handleSaveKey() async {
    final rawKey = _apiKeyController.text;
    final trimmedKey = rawKey.trim();

    if (trimmedKey.isEmpty) {
      setState(() {
        _errorMessage = 'Trading API Key cannot be empty or whitespace.';
      });
      return;
    }

    setState(() {
      _isSubmitting = true;
      _errorMessage = null;
    });

    try {
      final auth = widget.authManager ?? TradingAuthManager.instance;
      await auth.setTradingKey(trimmedKey);

      final net = widget.networkManager ?? NetworkManager.instance;
      await net.reloadTradingKey(authManager: auth);

      if (!mounted) return;

      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Trading API key saved securely on this device.'),
          backgroundColor: Color(0xFF161B22),
          duration: Duration(seconds: 2),
        ),
      );

      _apiKeyController.clear();

      if (widget.onProvisionSuccess != null) {
        widget.onProvisionSuccess!();
      } else {
        Navigator.of(context).pushReplacement(
          MaterialPageRoute(builder: (_) => const MainNavigation()),
        );
      }
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Failed to securely store Trading API Key. Please try again.';
      });
    } finally {
      if (mounted) {
        setState(() {
          _isSubmitting = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      body: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24.0),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Container(
                padding: const EdgeInsets.all(16),
                decoration: const BoxDecoration(
                  gradient: LinearGradient(
                    colors: [Colors.cyanAccent, Colors.blueAccent],
                  ),
                  shape: BoxShape.circle,
                ),
                child: const Icon(Icons.radar, color: Colors.black, size: 40),
              ),
              const SizedBox(height: 16),
              const Text(
                'RAHUUL_RADAR Enterprise',
                style: TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                  fontSize: 22,
                ),
              ),
              const SizedBox(height: 6),
              const Text(
                'Trading API Key Authorization',
                style: TextStyle(color: Colors.grey, fontSize: 13),
              ),
              const SizedBox(height: 24),
              Container(
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: const Color(0xFF161B22),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: Colors.white12),
                ),
                child: const Row(
                  children: [
                    Icon(Icons.shield_outlined, color: Colors.cyanAccent, size: 20),
                    SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        'Hardware Keystore Encrypted • Local Trading Authorization',
                        style: TextStyle(color: Colors.white70, fontSize: 11),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 20),
              TextField(
                controller: _apiKeyController,
                obscureText: _obscureKey,
                style: const TextStyle(color: Colors.white),
                decoration: InputDecoration(
                  labelText: 'Trading API Key',
                  labelStyle: const TextStyle(color: Colors.grey),
                  hintText: 'Enter provisioned RADAR_API_KEY',
                  hintStyle: const TextStyle(color: Colors.white24, fontSize: 13),
                  filled: true,
                  fillColor: const Color(0xFF161B22),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(12),
                    borderSide: BorderSide.none,
                  ),
                  prefixIcon: const Icon(
                    Icons.key_outlined,
                    color: Colors.cyanAccent,
                  ),
                  suffixIcon: IconButton(
                    icon: Icon(
                      _obscureKey ? Icons.visibility_outlined : Icons.visibility_off_outlined,
                      color: Colors.grey,
                    ),
                    onPressed: () => setState(() => _obscureKey = !_obscureKey),
                  ),
                ),
              ),
              if (_errorMessage != null) ...[
                const SizedBox(height: 8),
                Align(
                  alignment: Alignment.centerLeft,
                  child: Text(
                    _errorMessage!,
                    style: const TextStyle(color: Colors.redAccent, fontSize: 12),
                  ),
                ),
              ],
              const SizedBox(height: 20),
              ElevatedButton(
                onPressed: _isSubmitting ? null : _handleSaveKey,
                style: ElevatedButton.styleFrom(
                  backgroundColor: Colors.cyanAccent,
                  foregroundColor: Colors.black,
                  minimumSize: const Size(double.infinity, 48),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                  ),
                ),
                child: _isSubmitting
                    ? const SizedBox(
                        height: 20,
                        width: 20,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          valueColor: AlwaysStoppedAnimation<Color>(Colors.black),
                        ),
                      )
                    : const Text(
                        'SAVE KEY & LAUNCH WORKSPACE',
                        style: TextStyle(fontWeight: FontWeight.bold),
                      ),
              ),
              const SizedBox(height: 16),
              OutlinedButton.icon(
                onPressed: null,
                icon: const Icon(
                  Icons.g_mobiledata,
                  size: 24,
                  color: Colors.grey,
                ),
                label: const Text(
                  'Sign in with Google Enterprise SSO (Not Available)',
                  style: TextStyle(color: Colors.grey),
                ),
                style: OutlinedButton.styleFrom(
                  minimumSize: const Size(double.infinity, 44),
                  side: const BorderSide(color: Colors.white10),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
