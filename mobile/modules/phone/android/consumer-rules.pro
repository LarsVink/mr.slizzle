# The background library (androidx.work) creates its database by name. Without this, shrinking the app
# removes the constructor and the app crashes at every start.
-keep class * extends androidx.room.RoomDatabase { <init>(); }
