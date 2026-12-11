import 'package:flutter/material.dart';
import '../../../core/auth/trading_auth_manager.dart';
import '../../../core/network/network_manager.dart';
import '../../../core/network/websocket_manager.dart';
import '../../../data/repositories/cloud_workspace_repository.dart';
import '../auth/login_screen.dart';

class UserProfileScreen extends StatefulWidget {
  final TradingAuthManager? authManager;
  final NetworkManager? networkManager;
  final Widget? loginDestination;
  final VoidCallback? onLogoutSuccess;

  const UserProfileScreen({
    super.key,
    this.authManager,
    this.networkManager,
    this.loginDestination,
    this.onLogoutSuccess,
  });

  @override
  State<UserProfileScreen> createState() => _UserProfileScreenState();
}

class _UserProfileScreenState extends State<UserProfileScreen>
    with SingleTickerProviderStateMixin {
  final CloudWorkspaceRepository _repo = CloudWorkspaceRepository();
  late TabController _tabController;
  bool _isLoggingOut = false;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 4, vsync: this);
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _handleLogoutPrompt() async {
    if (_isLoggingOut) return;

    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: !_isLoggingOut,
      builder: (ctx) => AlertDialog(
        backgroundColor: const Color(0xFF161B22),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: BorderSide(color: Colors.redAccent.withValues(alpha: 0.3)),
        ),
        title: const Row(
          children: [
            Icon(Icons.warning_amber_rounded, color: Colors.redAccent),
            SizedBox(width: 8),
            Text(
              'Disconnect Trading Key',
              style: TextStyle(
                color: Colors.white,
                fontSize: 17,
                fontWeight: FontWeight.bold,
              ),
            ),
          ],
        ),
        content: const Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '• This removes the Trading API key from this device.\n'
              '• Subsequent authenticated trading requests from this device will no longer carry the key.\n'
              '• This does NOT revoke or rotate the server-side RADAR_API_KEY.',
              style: TextStyle(
                color: Colors.white70,
                fontSize: 13,
                height: 1.5,
              ),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('CANCEL', style: TextStyle(color: Colors.grey)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: Colors.redAccent,
              foregroundColor: Colors.white,
            ),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('DISCONNECT', style: TextStyle(fontWeight: FontWeight.bold)),
          ),
        ],
      ),
    );

    if (confirmed == true && mounted) {
      await _executeLogout();
    }
  }

  Future<void> _executeLogout() async {
    if (_isLoggingOut) return;

    setState(() {
      _isLoggingOut = true;
      _errorMessage = null;
    });

    final auth = widget.authManager ?? TradingAuthManager.instance;
    final net = widget.networkManager ?? NetworkManager.instance;

    try {
      // Immediately disconnect active WebSocket and cancel any reconnect timers
      WebSocketManager.instance.disconnect();

      // Step 2: Clear key from secure hardware storage
      await auth.clearTradingKey();

      // Step 3: Only after secure storage deletion succeeds, clear in-memory cache
      net.clearCachedTradingKey();

      // Step 4: Confirm in-memory cache no longer contains key
      if (net.hasCachedTradingKey) {
        throw Exception('Failed to clear cached trading key');
      }

      if (!mounted) return;

      // Step 5: Navigate to LoginScreen and clear previous navigation stack
      if (widget.onLogoutSuccess != null) {
        widget.onLogoutSuccess!();
      } else {
        Navigator.of(context).pushAndRemoveUntil(
          MaterialPageRoute(
            builder: (_) => widget.loginDestination ?? LoginScreen(
              authManager: auth,
              networkManager: net,
            ),
          ),
          (route) => false,
        );
      }
    } catch (_) {
      if (!mounted) return;

      // In case of storage/clearing failure, keep in-memory cache consistent
      try {
        await net.reloadTradingKey(authManager: auth);
      } catch (_) {}

      if (!mounted) return;

      setState(() {
        _errorMessage = 'Failed to remove Trading API Key from device. Please try again.';
      });

      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Failed to remove Trading API Key from device. Please try again.'),
          backgroundColor: Colors.redAccent,
        ),
      );
    } finally {
      if (mounted) {
        setState(() {
          _isLoggingOut = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final user = _repo.getCurrentUser();
    final backups = _repo.getBackupHistory();
    final devices = _repo.getActiveDevices();

    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B0E14),
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: const LinearGradient(
                  colors: [Colors.cyanAccent, Colors.blueAccent],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.cloud_done,
                color: Colors.black,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Text(
              'Cloud Workspace & Profile Hub',
              style: TextStyle(fontWeight: FontWeight.bold, fontSize: 17),
            ),
          ],
        ),
        actions: [
          IconButton(
            tooltip: 'Disconnect Trading Key',
            icon: const Icon(Icons.logout, color: Colors.redAccent),
            onPressed: _isLoggingOut ? null : _handleLogoutPrompt,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          tabs: const [
            Tab(text: 'Profile'),
            Tab(text: 'Devices'),
            Tab(text: 'Backup'),
            Tab(text: 'License'),
          ],
        ),
      ),
      body: TabBarView(
        controller: _tabController,
        children: [
          _buildProfileTab(user),
          _buildDevicesTab(devices),
          _buildBackupTab(backups),
          _buildLicenseTab(user),
        ],
      ),
    );
  }

  Widget _buildProfileTab(UserProfileModel user) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.cyanAccent.withValues(alpha: 0.4)),
          ),
          child: Row(
            children: [
              const CircleAvatar(
                radius: 28,
                backgroundColor: Colors.cyanAccent,
                child: Icon(Icons.person, color: Colors.black, size: 32),
              ),
              const SizedBox(width: 14),
              Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    user.name,
                    style: const TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 16,
                    ),
                  ),
                  Text(
                    user.email,
                    style: const TextStyle(color: Colors.grey, fontSize: 12),
                  ),
                  const SizedBox(height: 4),
                  Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 8,
                      vertical: 2,
                    ),
                    decoration: BoxDecoration(
                      color: Colors.purpleAccent.withValues(alpha: 0.2),
                      borderRadius: BorderRadius.circular(4),
                    ),
                    child: Text(
                      user.planTier,
                      style: const TextStyle(
                        color: Colors.purpleAccent,
                        fontSize: 10,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.redAccent.withValues(alpha: 0.3)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Row(
                children: [
                  Icon(Icons.security, color: Colors.redAccent, size: 20),
                  SizedBox(width: 8),
                  Text(
                    'Trading Authentication',
                    style: TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 14,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              const Text(
                'Disconnect this device by removing the locally stored Trading API Key. Server-side credentials remain unaffected.',
                style: TextStyle(color: Colors.grey, fontSize: 12),
              ),
              if (_errorMessage != null) ...[
                const SizedBox(height: 12),
                Container(
                  padding: const EdgeInsets.all(8),
                  decoration: BoxDecoration(
                    color: Colors.red.withValues(alpha: 0.1),
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(color: Colors.redAccent.withValues(alpha: 0.4)),
                  ),
                  child: Text(
                    _errorMessage!,
                    style: const TextStyle(color: Colors.redAccent, fontSize: 12),
                  ),
                ),
              ],
              const SizedBox(height: 16),
              SizedBox(
                width: double.infinity,
                child: ElevatedButton.icon(
                  onPressed: _isLoggingOut ? null : _handleLogoutPrompt,
                  icon: _isLoggingOut
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                        )
                      : const Icon(Icons.logout, size: 18),
                  label: Text(
                    _isLoggingOut ? 'DISCONNECTING...' : 'DISCONNECT TRADING KEY',
                    style: const TextStyle(
                      fontWeight: FontWeight.bold,
                      letterSpacing: 1,
                    ),
                  ),
                  style: ElevatedButton.styleFrom(
                    backgroundColor: Colors.red.shade900.withValues(alpha: 0.8),
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(8),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildDevicesTab(List<String> devices) {
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: devices.length,
      itemBuilder: (ctx, i) {
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 10),
          child: ListTile(
            leading: const Icon(Icons.devices, color: Colors.cyanAccent),
            title: Text(
              devices[i],
              style: const TextStyle(
                color: Colors.white,
                fontSize: 12,
                fontWeight: FontWeight.bold,
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildBackupTab(List<CloudBackupRecordModel> backups) {
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: backups.length,
      itemBuilder: (ctx, i) {
        final bk = backups[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 10),
          child: ListTile(
            title: Text(
              '${bk.backupId} (${bk.sizeKb})',
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.bold,
                fontSize: 13,
              ),
            ),
            subtitle: Text(
              'Device: ${bk.deviceName} • Saved: ${bk.timestamp}',
              style: const TextStyle(color: Colors.grey, fontSize: 11),
            ),
            trailing: const Icon(
              Icons.cloud_download_outlined,
              color: Colors.greenAccent,
            ),
          ),
        );
      },
    );
  }

  Widget _buildLicenseTab(UserProfileModel user) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(
              color: Colors.purpleAccent.withValues(alpha: 0.4),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Module 6 — Active License: ${user.planTier}',
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                  fontSize: 14,
                ),
              ),
              const SizedBox(height: 10),
              const Text(
                '• Unlimited Multi-Broker Connections.\n'
                '• AI Master Decision Engine AMD v1 Enabled.\n'
                '• Real-time Encrypted Cloud Sync across 5 devices.\n'
                '• 24/7 Priority SLA & Dedicated Cloud Instance.',
                style: TextStyle(
                  color: Colors.white70,
                  fontSize: 12,
                  height: 1.4,
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }
}
