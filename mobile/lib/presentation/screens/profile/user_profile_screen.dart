import 'package:flutter/material.dart';
import '../../../core/auth/trading_auth_manager.dart';
import '../../../core/network/network_manager.dart';
import '../../../core/network/websocket_manager.dart';
import '../../../data/repositories/cloud_workspace_repository.dart';
import '../auth/login_screen.dart';

class UserProfileScreen extends StatefulWidget {
  final TradingAuthManager? authManager;
  final NetworkManager? networkManager;
  final CloudWorkspaceRepository? repository;
  final Widget? loginDestination;
  final VoidCallback? onLogoutSuccess;

  const UserProfileScreen({
    super.key,
    this.authManager,
    this.networkManager,
    this.repository,
    this.loginDestination,
    this.onLogoutSuccess,
  });

  @override
  State<UserProfileScreen> createState() => _UserProfileScreenState();
}

class _UserProfileScreenState extends State<UserProfileScreen>
    with SingleTickerProviderStateMixin {
  late final CloudWorkspaceRepository _repo =
      widget.repository ?? const CloudWorkspaceRepository();
  late TabController _tabController;

  bool _isLoadingWorkspace = false;
  String? _workspaceError;
  UserProfileModel? _user;
  List<CloudBackupRecordModel> _backups = const [];
  List<String> _devices = const [];
  bool? _hasTradingKeySession;

  bool _isLoggingOut = false;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 4, vsync: this);
    _loadWorkspaceData();
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _loadWorkspaceData() async {
    setState(() {
      _isLoadingWorkspace = true;
      _workspaceError = null;
    });

    final auth = widget.authManager ?? TradingAuthManager.instance;
    try {
      final results = await Future.wait([
        _repo.fetchCurrentUser(),
        _repo.fetchBackupHistory(),
        _repo.fetchActiveDevices(),
        auth.hasTradingKey(),
      ]);
      if (!mounted) return;
      setState(() {
        _user = results[0] as UserProfileModel?;
        _backups = results[1] as List<CloudBackupRecordModel>;
        _devices = results[2] as List<String>;
        _hasTradingKeySession = results[3] as bool;
        _isLoadingWorkspace = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _workspaceError = e.toString().replaceFirst('Exception: ', '');
        _isLoadingWorkspace = false;
      });
    }
  }

  Future<void> _handleLogoutPrompt() async {
    if (_isLoggingOut) return;

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: !_isLoggingOut,
      builder: (ctx) => AlertDialog(
        backgroundColor: theme.cardColor,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: BorderSide(color: colors.error.withValues(alpha: 0.35)),
        ),
        title: Row(
          children: [
            Icon(Icons.warning_amber_rounded, color: colors.error),
            const SizedBox(width: 8),
            Text(
              'Disconnect Trading Key',
              style: TextStyle(
                color: colors.onSurface,
                fontSize: 17,
                fontWeight: FontWeight.bold,
              ),
            ),
          ],
        ),
        content: Text(
          '• This removes the Trading API key from this device.\n'
          '• Subsequent authenticated trading requests from this device will no longer carry the key.\n'
          '• This does NOT revoke or rotate the server-side RADAR_API_KEY.',
          style: TextStyle(
            color: colors.onSurface.withValues(alpha: 0.8),
            fontSize: 13,
            height: 1.5,
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('CANCEL'),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: colors.error,
              foregroundColor: colors.onError,
            ),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text(
              'DISCONNECT',
              style: TextStyle(fontWeight: FontWeight.bold),
            ),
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
      WebSocketManager.instance.disconnect();
      await auth.clearTradingKey();
      net.clearCachedTradingKey();

      if (net.hasCachedTradingKey) {
        throw Exception('Failed to clear cached trading key');
      }

      if (!mounted) return;

      if (widget.onLogoutSuccess != null) {
        widget.onLogoutSuccess!();
      } else {
        Navigator.of(context).pushAndRemoveUntil(
          MaterialPageRoute(
            builder: (_) =>
                widget.loginDestination ??
                LoginScreen(authManager: auth, networkManager: net),
          ),
          (route) => false,
        );
      }
    } catch (_) {
      if (!mounted) return;

      try {
        await net.reloadTradingKey(authManager: auth);
      } catch (_) {}

      if (!mounted) return;

      setState(() {
        _errorMessage =
            'Failed to remove Trading API Key from device. Please try again.';
      });

      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Failed to remove Trading API Key from device. Please try again.',
          ),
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
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;

    return Scaffold(
      backgroundColor: theme.scaffoldBackgroundColor,
      appBar: AppBar(
        backgroundColor: theme.scaffoldBackgroundColor,
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  colors: [
                    isDark ? Colors.cyanAccent : colors.primary,
                    Colors.blueAccent,
                  ],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: Icon(
                Icons.cloud_outlined,
                color: isDark ? Colors.black : Colors.white,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Flexible(
              child: Text(
                'Cloud Workspace & Profile Hub',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 17),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            tooltip: 'Disconnect Trading Key',
            icon: Icon(Icons.logout, color: colors.error),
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
          _buildProfileTab(theme),
          _buildDevicesTab(theme),
          _buildBackupTab(theme),
          _buildLicenseTab(theme),
        ],
      ),
    );
  }

  Widget _buildUnavailableCard(
    ThemeData theme, {
    required IconData icon,
    required String title,
    required String subtitle,
    bool showRetry = false,
  }) {
    final colors = theme.colorScheme;
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 36,
              color: showRetry
                  ? colors.error
                  : colors.onSurface.withValues(alpha: 0.45),
            ),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: colors.onSurface,
                fontWeight: FontWeight.bold,
                fontSize: 14,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              subtitle,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.68),
                fontSize: 12,
              ),
            ),
            if (showRetry) ...[
              const SizedBox(height: 14),
              FilledButton.icon(
                onPressed: _isLoadingWorkspace ? null : _loadWorkspaceData,
                icon: const Icon(Icons.refresh, size: 16),
                label: const Text('Retry'),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildProfileTab(ThemeData theme) {
    final colors = theme.colorScheme;
    final user = _user;
    final sessionLabel = _hasTradingKeySession == null
        ? 'Checking...'
        : (_hasTradingKeySession! ? 'Configured on Device' : 'Not Configured');

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: theme.cardColor,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: theme.dividerColor),
          ),
          child: Row(
            children: [
              CircleAvatar(
                radius: 28,
                backgroundColor: colors.primary.withValues(alpha: 0.16),
                child: Icon(Icons.person, color: colors.primary, size: 30),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      user?.name ?? 'Profile Information Unavailable',
                      style: TextStyle(
                        color: colors.onSurface,
                        fontWeight: FontWeight.bold,
                        fontSize: 15,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      _workspaceError != null
                          ? 'Error: $_workspaceError'
                          : (user?.email ?? 'Account Email: N/A'),
                      style: TextStyle(
                        color: _workspaceError != null
                            ? colors.error
                            : colors.onSurface.withValues(alpha: 0.65),
                        fontSize: 12,
                      ),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      'Trading Session: $sessionLabel',
                      style: TextStyle(
                        color: colors.primary,
                        fontSize: 11,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ],
                ),
              ),
              if (_workspaceError != null)
                IconButton(
                  icon: const Icon(Icons.refresh),
                  onPressed: _isLoadingWorkspace ? null : _loadWorkspaceData,
                ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: theme.cardColor,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: colors.error.withValues(alpha: 0.35)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(Icons.security, color: colors.error, size: 20),
                  const SizedBox(width: 8),
                  Text(
                    'Trading Authentication',
                    style: TextStyle(
                      color: colors.onSurface,
                      fontWeight: FontWeight.bold,
                      fontSize: 14,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              Text(
                'Disconnect this device by removing the locally stored Trading API Key. Server-side credentials remain unaffected.',
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.7),
                  fontSize: 12,
                ),
              ),
              if (_errorMessage != null) ...[
                const SizedBox(height: 12),
                Container(
                  padding: const EdgeInsets.all(8),
                  decoration: BoxDecoration(
                    color: colors.error.withValues(alpha: 0.1),
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(
                      color: colors.error.withValues(alpha: 0.4),
                    ),
                  ),
                  child: Text(
                    _errorMessage!,
                    style: TextStyle(color: colors.error, fontSize: 12),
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
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            color: Colors.white,
                          ),
                        )
                      : const Icon(Icons.logout, size: 18),
                  label: Text(
                    _isLoggingOut
                        ? 'DISCONNECTING...'
                        : 'DISCONNECT TRADING KEY',
                    style: const TextStyle(
                      fontWeight: FontWeight.bold,
                      letterSpacing: 1,
                    ),
                  ),
                  style: ElevatedButton.styleFrom(
                    backgroundColor: Colors.red.shade900.withValues(alpha: 0.85),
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

  Widget _buildDevicesTab(ThemeData theme) {
    if (_isLoadingWorkspace) {
      return const Center(child: CircularProgressIndicator());
    }
    if (_workspaceError != null) {
      return _buildUnavailableCard(
        theme,
        icon: Icons.error_outline,
        title: 'DEVICE INFORMATION UNAVAILABLE',
        subtitle: _workspaceError!,
        showRetry: true,
      );
    }
    if (_devices.isEmpty) {
      return _buildUnavailableCard(
        theme,
        icon: Icons.devices_other,
        title: 'DEVICE INFORMATION UNAVAILABLE',
        subtitle:
            'No verified device-management service is connected. Device revocation is disabled.',
      );
    }

    final colors = theme.colorScheme;
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: _devices.length,
      itemBuilder: (ctx, i) {
        return Card(
          color: theme.cardColor,
          margin: const EdgeInsets.only(bottom: 10),
          child: ListTile(
            leading: Icon(Icons.devices, color: colors.primary),
            title: Text(
              _devices[i],
              style: TextStyle(
                color: colors.onSurface,
                fontSize: 12,
                fontWeight: FontWeight.bold,
              ),
            ),
            trailing: const OutlinedButton(
              onPressed: null,
              child: Text('Revoke Unavailable', style: TextStyle(fontSize: 10)),
            ),
          ),
        );
      },
    );
  }

  Widget _buildBackupTab(ThemeData theme) {
    if (_isLoadingWorkspace) {
      return const Center(child: CircularProgressIndicator());
    }
    if (_workspaceError != null) {
      return _buildUnavailableCard(
        theme,
        icon: Icons.error_outline,
        title: 'CLOUD BACKUP UNAVAILABLE',
        subtitle: _workspaceError!,
        showRetry: true,
      );
    }
    if (_backups.isEmpty) {
      return Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            _buildUnavailableCard(
              theme,
              icon: Icons.cloud_off_outlined,
              title: 'CLOUD BACKUP UNAVAILABLE',
              subtitle:
                  'No verified cloud backup service is connected. Create, Restore, and Delete actions are disabled.',
            ),
            const SizedBox(height: 12),
            const Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                OutlinedButton(
                  onPressed: null,
                  child: Text('Create Backup'),
                ),
                SizedBox(width: 8),
                OutlinedButton(
                  onPressed: null,
                  child: Text('Restore'),
                ),
              ],
            ),
          ],
        ),
      );
    }

    final colors = theme.colorScheme;
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: _backups.length,
      itemBuilder: (ctx, i) {
        final bk = _backups[i];
        return Card(
          color: theme.cardColor,
          margin: const EdgeInsets.only(bottom: 10),
          child: ListTile(
            title: Text(
              '${bk.backupId} (${bk.sizeKb})',
              style: TextStyle(
                color: colors.onSurface,
                fontWeight: FontWeight.bold,
                fontSize: 13,
              ),
            ),
            subtitle: Text(
              'Device: ${bk.deviceName} • Saved: ${bk.timestamp}',
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.65),
                fontSize: 11,
              ),
            ),
            trailing: const OutlinedButton(
              onPressed: null,
              child: Text('Restore', style: TextStyle(fontSize: 10)),
            ),
          ),
        );
      },
    );
  }

  Widget _buildLicenseTab(ThemeData theme) {
    final user = _user;
    if (_isLoadingWorkspace) {
      return const Center(child: CircularProgressIndicator());
    }
    if (user == null || user.planTier == null) {
      return _buildUnavailableCard(
        theme,
        icon: Icons.verified_user_outlined,
        title: 'LICENSE INFORMATION UNAVAILABLE',
        subtitle:
            _workspaceError ??
            'No verified account licensing service is connected.',
        showRetry: _workspaceError != null,
      );
    }

    final colors = theme.colorScheme;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: theme.cardColor,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: theme.dividerColor),
          ),
          child: Text(
            'Plan Tier: ${user.planTier}',
            style: TextStyle(
              color: colors.onSurface,
              fontWeight: FontWeight.bold,
              fontSize: 14,
            ),
          ),
        ),
      ],
    );
  }
}
