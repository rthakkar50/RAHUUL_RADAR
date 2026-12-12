class UserProfileModel {
  final String? userId;
  final String? name;
  final String? email;
  final String? planTier;
  final String? activeDevice;
  final bool isCloudSyncEnabled;

  const UserProfileModel({
    this.userId,
    this.name,
    this.email,
    this.planTier,
    this.activeDevice,
    this.isCloudSyncEnabled = false,
  });
}

class CloudBackupRecordModel {
  final String backupId;
  final String timestamp;
  final String deviceName;
  final String sizeKb;

  const CloudBackupRecordModel({
    required this.backupId,
    required this.timestamp,
    required this.deviceName,
    required this.sizeKb,
  });
}

class CloudWorkspaceRepository {
  const CloudWorkspaceRepository();

  /// No backend profile endpoint exists yet; returns null rather than demo data.
  Future<UserProfileModel?> fetchCurrentUser() async => null;

  /// No backend cloud backup endpoint exists yet; returns empty list.
  Future<List<CloudBackupRecordModel>> fetchBackupHistory() async => const [];

  /// No backend device-management endpoint exists yet; returns empty list.
  Future<List<String>> fetchActiveDevices() async => const [];
}
