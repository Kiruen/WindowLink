package io.windowlink.mobile;
import android.content.SharedPreferences;
import android.security.keystore.*;
import android.util.Base64;
import java.security.KeyStore;
import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;

final class Pairing {
    private static final String PREFIX="paired.host.";
    static String name(SharedPreferences prefs,String host){
        return prefs.getString("device.name."+host,prefs.getString("device.host."+host,"远程电脑"));
    }
    static void connected(SharedPreferences prefs,String origin,String name){
        String host=URI.create(origin).getHost();
        SharedPreferences.Editor edit=prefs.edit();
        if(!name.isEmpty())edit.putString("device.host."+host,name);
        if(prefs.contains(PREFIX+host))edit.putString("paired.latest",host)
            .putLong("device.last."+host,System.currentTimeMillis());
        edit.apply();
    }
    static SecretKey key() throws Exception {
        KeyStore ks=KeyStore.getInstance("AndroidKeyStore"); ks.load(null);
        if(ks.containsAlias("wl"))return (SecretKey)ks.getKey("wl",null);
        KeyGenerator gen=KeyGenerator.getInstance("AES","AndroidKeyStore");
        gen.init(new KeyGenParameterSpec.Builder("wl",KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes("GCM").setEncryptionPaddings("NoPadding").build());
        return gen.generateKey();
    }
    static void save(SharedPreferences prefs,String invite) throws Exception {
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE,key());
        String data=Base64.encodeToString(cipher.getIV(),2)+"."+Base64.encodeToString(cipher.doFinal(invite.getBytes("UTF-8")),2);
        String legacy=prefs.getString("paired","");
        String previous=decrypt(legacy);
        String host=URI.create(invite).getHost();
        SharedPreferences.Editor edit=prefs.edit();
        if(!previous.isEmpty()&&!host.equals(URI.create(previous).getHost()))
            edit.putString(PREFIX+URI.create(previous).getHost(),legacy);
        edit.remove("paired").putString(PREFIX+host,data).putString("paired.latest",host).apply();
    }
    static String load(SharedPreferences prefs){
        List<String> devices=list(prefs);
        String startup=prefs.getString("device.startup","");
        if(!startup.isEmpty()){
            for(String link:devices)if(startup.equals(URI.create(link).getHost()))return link;
            return "";
        }
        return devices.isEmpty()?"":devices.get(0);
    }
    static List<String> list(SharedPreferences prefs){
        List<String> result=new ArrayList<>();
        String latest=PREFIX+prefs.getString("paired.latest","");
        add(result,decrypt(prefs.getString(latest,"")));
        add(result,decrypt(prefs.getString("paired","")));
        for(String key:prefs.getAll().keySet()){
            if(key.startsWith(PREFIX)&&!key.equals(latest))add(result,decrypt(prefs.getString(key,"")));
        }
        return result;
    }
    private static void add(List<String> result,String invite){
        if(!invite.isEmpty()&&!result.contains(invite))result.add(invite);
    }
    static void forget(SharedPreferences prefs,String host){
        SharedPreferences.Editor edit=prefs.edit().remove(PREFIX+host)
            .remove("device.host."+host).remove("device.name."+host)
            .remove("device.pin."+host).remove("device.last."+host);
        if(host.equals(prefs.getString("device.startup","")))
            edit.remove("device.startup").putBoolean("auto.reconnect",false);
        if(host.equals(prefs.getString("paired.latest","")))edit.remove("paired.latest");
        String legacy=decrypt(prefs.getString("paired",""));
        if(!legacy.isEmpty()&&host.equals(URI.create(legacy).getHost()))edit.remove("paired");
        edit.apply();
    }
    private static String decrypt(String data){
        try{
            String[] parts=data.split("[.]");
            if(parts.length!=2)return "";
            Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,Base64.decode(parts[0],2)));
            return new String(c.doFinal(Base64.decode(parts[1],2)),"UTF-8");
        }catch(Exception invalid){return "";}
    }
}
